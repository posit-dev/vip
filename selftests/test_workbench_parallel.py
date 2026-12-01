"""Selftests for #484 Workbench parallelization: login lock + hybrid grouping."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip.attest import UNPROVEN_SENTINEL
from vip_tests.workbench import barrier, login
from vip_tests.workbench import conftest as wb


class TestOidcLoginLock:
    def test_lock_path_is_stable_and_url_scoped(self, tmp_path):
        a1 = wb._login_lock_path("https://wb.example.com")
        a2 = wb._login_lock_path("https://wb.example.com")
        b = wb._login_lock_path("https://other.example.com")
        assert a1 == a2  # stable for the same URL
        assert a1 != b  # distinct deployments get distinct locks
        assert a1.name.endswith(".lock")

    def test_lock_serializes_then_releases(self):
        url = "https://wb.example.com/serialize"
        with wb.oidc_login_lock(url):
            pass
        # Lock released: a fresh instance can acquire immediately.
        other = FileLock(str(wb._login_lock_path(url)))
        other.acquire(timeout=1)
        other.release()

    def test_lock_released_when_body_raises(self):
        # The lock must release even if the protected body raises, or a stale cross-worker
        # lock file would stall every other worker for the full timeout on each login.
        url = "https://wb.example.com/raises"
        with pytest.raises(RuntimeError), wb.oidc_login_lock(url):
            raise RuntimeError("boom inside the lock")
        other = FileLock(str(wb._login_lock_path(url)))
        other.acquire(timeout=1)  # would block/raise Timeout if the lock leaked
        other.release()

    def test_lock_proceeds_on_timeout(self, caplog):
        url = "https://wb.example.com/contended"
        blocker = FileLock(str(wb._login_lock_path(url)))
        blocker.acquire()
        try:
            entered = False
            with (
                caplog.at_level(logging.WARNING),
                # Surfaced as a warning too, so contention is visible in pytest's summary.
                pytest.warns(UserWarning, match="proceeding without it"),
                wb.oidc_login_lock(url, timeout=0.2),
            ):
                entered = True
            assert entered  # proceeded despite not holding the lock
            assert "proceeding without it" in caplog.text
        finally:
            blocker.release()


class _FakeButton:
    def __init__(self):
        self.clicked = False

    def click(self):
        self.clicked = True


class _FakeLogo:
    def __init__(self, *, appears: bool):
        self._appears = appears

    def wait_for(self, *, state, timeout):
        if not self._appears:
            # Model the real timeout: Playwright raises PlaywrightTimeoutError, which is
            # what _silent_sso_signin catches. A different exception type must propagate.
            raise PlaywrightTimeoutError("homepage never appeared")


class TestSilentSsoSignin:
    def test_returns_true_and_uses_lock_when_homepage_appears(self, monkeypatch):
        used = {"locked": False}

        import contextlib

        @contextlib.contextmanager
        def _spy_lock(url):
            used["locked"] = True
            used["url"] = url
            yield

        monkeypatch.setattr(login, "oidc_login_lock", _spy_lock)
        button = _FakeButton()
        ok = wb._silent_sso_signin(button, _FakeLogo(appears=True), "https://wb.example.com")
        assert ok is True
        assert button.clicked is True
        assert used["locked"] is True
        assert used["url"] == "https://wb.example.com"

    def test_returns_false_when_homepage_never_appears(self, monkeypatch):
        import contextlib

        monkeypatch.setattr(login, "oidc_login_lock", lambda url: contextlib.nullcontext())
        ok = wb._silent_sso_signin(_FakeButton(), _FakeLogo(appears=False), "https://wb.x")
        assert ok is False

    def test_non_playwright_error_propagates(self, monkeypatch):
        # A crashed page / bug in the helper must surface as a real failure, not be
        # laundered into False (which the caller turns into a misleading graceful skip).
        import contextlib

        class _BrokenLogo:
            def wait_for(self, *, state, timeout):
                raise RuntimeError("page crashed mid-login")

        monkeypatch.setattr(login, "oidc_login_lock", lambda url: contextlib.nullcontext())
        with pytest.raises(RuntimeError, match="page crashed"):
            wb._silent_sso_signin(_FakeButton(), _BrokenLogo(), "https://wb.x")

    def test_waits_the_sso_roundtrip_timeout_not_the_page_load_one(self, monkeypatch):
        # issue #263: a SAML round-trip (IdP redirect, assertion POST, Workbench's own
        # validation) took longer than TIMEOUT_PAGE_LOAD (15s) under real IdP latency,
        # which read as "no usable IdP session" and skipped a login that was still
        # completing. Guard that the click-through waits the longer, dedicated budget.
        import contextlib

        captured: dict[str, int] = {}

        class _TimeoutCapturingLogo:
            def wait_for(self, *, state, timeout):
                captured["timeout"] = timeout

        monkeypatch.setattr(login, "oidc_login_lock", lambda url: contextlib.nullcontext())
        wb._silent_sso_signin(_FakeButton(), _TimeoutCapturingLogo(), "https://wb.x")
        assert captured["timeout"] == wb.TIMEOUT_SSO_ROUNDTRIP
        assert wb.TIMEOUT_SSO_ROUNDTRIP > wb.TIMEOUT_PAGE_LOAD


class TestWorkbenchGroupName:
    def test_ide_marker_wins(self):
        assert wb._workbench_group_name({"rstudio"}, "test_ide_launch") == "workbench_ide_rstudio"
        assert wb._workbench_group_name({"positron"}, "test_ide_launch") == "workbench_ide_positron"

    def test_api_ide_launch_groups_by_ide_like_the_ui_launch(self):
        assert (
            wb._workbench_group_name({"rstudio"}, "test_ide_launch_api") == "workbench_ide_rstudio"
        )

    def test_non_ide_groups_by_module_stripping_test_prefix(self):
        assert wb._workbench_group_name(set(), "test_packages") == "workbench_packages"
        assert wb._workbench_group_name(set(), "test_git_ops") == "workbench_git_ops"

    def test_module_without_test_prefix_kept_verbatim(self):
        assert wb._workbench_group_name(set(), "chronicle_probe") == "workbench_chronicle_probe"

    def test_multiple_ide_markers_raise_usage_error(self):
        # No item carries two IDE markers today, but the same fixed-order loop that
        # decides between them here must not silently pick the first one -- see the
        # matching guard in test_ide_extensions.py's cascade-skip fixture.
        with pytest.raises(pytest.UsageError, match="at most one IDE marker"):
            wb._workbench_group_name({"rstudio", "vscode"}, "test_ide_launch")


class _FakeMarker:
    def __init__(self, name):
        self.name = name


class _FakeItem:
    def __init__(self, path: Path, marker_names):
        self.path = path
        self.own_markers = [_FakeMarker("xdist_group"), _FakeMarker("workbench")]
        self._markers = [_FakeMarker(n) for n in marker_names]
        self.added: list[tuple[str, tuple]] = []

    def iter_markers(self):
        return list(self._markers)

    def add_marker(self, marker):
        # pytest.mark.xdist_group("g") -> mark object with .name and .args
        self.added.append((marker.name, marker.args))


class _FakeConfig:
    def __init__(self, session):
        self._session = session

    @property
    def stash(self):
        cfg = self

        class _Stash:
            def get(self, key, default=None):
                return cfg._session

        return _Stash()


class TestSessionTimeoutMessage:
    def _base(self, session_name, target_state, timeout_s):
        return (
            f"Session {session_name!r} did not reach {target_state} within {timeout_s}s "
            f"(no {target_state} or terminal status detected)."
        )

    def test_single_worker_is_just_the_base_message(self):
        msg = wb._session_timeout_message("VIP rstudio", "Active", 90, 1)
        assert msg == self._base("VIP rstudio", "Active", 90)
        assert "parallel workers" not in msg

    def test_multiple_workers_appends_capacity_hint(self):
        msg = wb._session_timeout_message("VIP rstudio", "Active", 90, 4)
        assert self._base("VIP rstudio", "Active", 90) in msg
        assert "parallel workers" in msg
        assert "reducing parallelism" in msg


class TestCollectionHook:
    def _wb_dir(self):
        return Path(wb.__file__).parent

    def test_no_auth_session_is_a_noop(self, monkeypatch):
        monkeypatch.delenv("VIP_TEST_USERNAME_PER_WORKER", raising=False)
        item = _FakeItem(self._wb_dir() / "test_packages.py", [])
        wb.pytest_collection_modifyitems(_FakeConfig(None), [item])
        assert item.added == []  # untouched under password / no-auth

    def test_per_worker_users_group_without_an_auth_session(self, monkeypatch):
        # Password auth with one account per worker can log in concurrently, so it spreads too.
        monkeypatch.setenv("VIP_TEST_USERNAME_PER_WORKER", "1")
        launch = _FakeItem(self._wb_dir() / "test_ide_launch.py", ["workbench", "vscode"])
        extensions = _FakeItem(self._wb_dir() / "test_ide_extensions.py", ["workbench", "vscode"])
        packages = _FakeItem(self._wb_dir() / "test_packages.py", ["workbench"])
        wb.pytest_collection_modifyitems(_FakeConfig(None), [launch, extensions, packages])
        assert launch.added == [("xdist_group", ("workbench_ide_vscode",))]
        assert (
            extensions.added == launch.added
        )  # an IDE's launch and extension tests share a worker
        assert packages.added == [("xdist_group", ("workbench_packages",))]

    def test_ide_item_grouped_by_ide(self):
        item = _FakeItem(self._wb_dir() / "test_ide_launch.py", ["workbench", "rstudio"])
        wb.pytest_collection_modifyitems(_FakeConfig(object()), [item])
        assert ("xdist_group", ("workbench_ide_rstudio",)) in item.added
        assert all(m.name != "xdist_group" for m in item.own_markers)  # old group stripped

    def test_non_ide_item_grouped_by_module(self):
        item = _FakeItem(self._wb_dir() / "test_packages.py", ["workbench"])
        wb.pytest_collection_modifyitems(_FakeConfig(object()), [item])
        assert ("xdist_group", ("workbench_packages",)) in item.added

    def test_non_workbench_item_ignored(self):
        item = _FakeItem(Path("/somewhere/connect/test_auth.py"), ["connect"])
        wb.pytest_collection_modifyitems(_FakeConfig(object()), [item])
        assert item.added == []


class TestExtensionSharesLaunchGroup:
    """#592: an extension scenario must join its IDE's launch group.

    ``pytest_collection_modifyitems`` groups purely off the IDE marker set on
    the item, independent of which file it came from -- so once
    test_ide_extensions.py's scenarios carry the same IDE markers as
    test_ide_launch.py's, they land in the same ``workbench_ide_<ide>`` group
    (and therefore the same xdist worker) for free.
    """

    def _wb_dir(self):
        return Path(wb.__file__).parent

    def test_vscode_extension_item_joins_vscode_launch_group(self):
        launch_item = _FakeItem(self._wb_dir() / "test_ide_launch.py", ["workbench", "vscode"])
        extensions_item = _FakeItem(
            self._wb_dir() / "test_ide_extensions.py", ["workbench", "vscode"]
        )
        config = _FakeConfig(object())
        wb.pytest_collection_modifyitems(config, [launch_item, extensions_item])

        launch_group = next(args for name, args in launch_item.added if name == "xdist_group")
        extensions_group = next(
            args for name, args in extensions_item.added if name == "xdist_group"
        )
        assert launch_group == extensions_group == ("workbench_ide_vscode",)


class TestRecordIdeLaunchOutcome:
    def test_first_record_sets_outcome(self):
        outcomes: dict[str, str] = {}
        wb._record_ide_launch_outcome(outcomes, "vscode", "passed")
        assert outcomes == {"vscode": "passed"}

    def test_setup_skip_then_no_call_leaves_skipped(self):
        # Models the real "IDE not configured" setup-phase skip: only one
        # phase ever reports (call never runs), so only one call happens.
        outcomes: dict[str, str] = {}
        wb._record_ide_launch_outcome(outcomes, "positron", "skipped")
        assert outcomes == {"positron": "skipped"}

    def test_passed_setup_then_failed_call_ends_failed(self):
        outcomes: dict[str, str] = {}
        wb._record_ide_launch_outcome(outcomes, "jupyter", "passed")
        wb._record_ide_launch_outcome(outcomes, "jupyter", "failed")
        assert outcomes == {"jupyter": "failed"}

    def test_later_passed_never_overwrites_earlier_skipped(self):
        # The guard this test exists for: a later phase reporting "passed"
        # must not erase an earlier non-passed verdict.
        outcomes: dict[str, str] = {}
        wb._record_ide_launch_outcome(outcomes, "rstudio", "skipped")
        wb._record_ide_launch_outcome(outcomes, "rstudio", "passed")
        assert outcomes == {"rstudio": "skipped"}

    def test_later_passed_never_overwrites_earlier_failed(self):
        outcomes: dict[str, str] = {}
        wb._record_ide_launch_outcome(outcomes, "vscode", "failed")
        wb._record_ide_launch_outcome(outcomes, "vscode", "passed")
        assert outcomes == {"vscode": "failed"}


class TestLaunchOutcome:
    @staticmethod
    def _skip_report(reason: str):
        return SimpleNamespace(outcome="skipped", longrepr=("f.py", 1, f"Skipped: {reason}"))

    def test_unproven_skip_is_recorded_as_unproven(self):
        report = self._skip_report(f"{UNPROVEN_SENTINEL}no kernel cards")
        assert wb._launch_outcome(report) == "unproven"

    def test_plain_skip_stays_skipped(self):
        assert wb._launch_outcome(self._skip_report("IDE not installed")) == "skipped"

    def test_non_skip_outcomes_pass_through(self):
        report = SimpleNamespace(outcome="failed", longrepr="boom")
        assert wb._launch_outcome(report) == "failed"

    def test_later_skipped_never_downgrades_unproven(self):
        outcomes: dict[str, str] = {}
        wb._record_ide_launch_outcome(outcomes, "jupyter", "unproven")
        wb._record_ide_launch_outcome(outcomes, "jupyter", "skipped")
        assert outcomes == {"jupyter": "unproven"}


class TestIdeExtensionSkipReason:
    def test_absence_means_run(self):
        # The critical rule: no recorded outcome at all -> None (run), never a skip.
        assert wb._ide_extension_skip_reason("vscode", None) is None

    def test_passed_means_run(self):
        assert wb._ide_extension_skip_reason("jupyter", "passed") is None

    def test_skipped_outcome_names_ide_and_outcome(self):
        reason = wb._ide_extension_skip_reason("positron", "skipped")
        assert reason is not None
        assert "Positron" in reason
        assert "skipped" in reason

    def test_failed_outcome_names_ide_and_outcome(self):
        reason = wb._ide_extension_skip_reason("vscode", "failed")
        assert reason is not None
        assert "VS Code" in reason
        assert "failed" in reason

    def test_unknown_ide_falls_back_to_marker_name(self):
        # Defensive: an ide not in _IDE_DISPLAY_NAMES still produces a message
        # rather than raising, naming the raw marker instead of a display name.
        reason = wb._ide_extension_skip_reason("made_up_ide", "failed")
        assert reason is not None
        assert "made_up_ide" in reason


class TestIdeLaunchOutcomeHookIntegration:
    """End-to-end: the real ``pytest_runtest_makereport`` hookwrapper, exercised
    via ``pytester`` against real pytest test execution rather than fake items.
    """

    def _run_and_capture_outcomes(self, pytester) -> dict[str, str]:
        # Delegate to the real hook (not a copy) and dump the stash it filled to
        # a file at session end, where the outer test can read it back.
        pytester.makeconftest(
            """
            import json

            import pytest
            from vip_tests.workbench import conftest as wb

            pytest_runtest_makereport = wb.pytest_runtest_makereport

            def pytest_sessionfinish(session):
                outcomes = session.config.stash.get(wb._ide_launch_outcome_key, {})
                (session.config.rootpath / "outcomes.json").write_text(json.dumps(outcomes))
            """
        )
        pytester.runpytest_inprocess()
        outcomes_path = pytester.path / "outcomes.json"
        if not outcomes_path.exists():
            return {}
        import json

        return json.loads(outcomes_path.read_text(encoding="utf-8"))

    def test_setup_skip_is_recorded_even_though_call_never_runs(self, pytester):
        pytester.makepyfile(
            test_ide_launch="""
            import pytest

            @pytest.fixture
            def _unavailable():
                pytest.skip("VS Code IDE not available in this Workbench deployment")

            @pytest.mark.vscode
            def test_launch_vscode(_unavailable):
                pass
            """
        )
        outcomes = self._run_and_capture_outcomes(pytester)
        assert outcomes == {"vscode": "skipped"}

    def test_call_failure_is_recorded(self, pytester):
        pytester.makepyfile(
            test_ide_launch="""
            import pytest

            @pytest.mark.jupyter
            def test_launch_jupyter():
                assert False, "boom"
            """
        )
        outcomes = self._run_and_capture_outcomes(pytester)
        assert outcomes == {"jupyter": "failed"}

    def test_full_pass_is_recorded(self, pytester):
        pytester.makepyfile(
            test_ide_launch="""
            import pytest

            @pytest.mark.rstudio
            def test_launch_rstudio():
                pass
            """
        )
        outcomes = self._run_and_capture_outcomes(pytester)
        assert outcomes == {"rstudio": "passed"}

    def test_non_launch_file_and_unmarked_tests_are_ignored(self, pytester):
        pytester.makepyfile(
            test_ide_launch="""
            def test_no_ide_marker():
                pass
            """,
            test_ide_extensions="""
            import pytest

            @pytest.mark.vscode
            def test_vscode_extensions():
                pass
            """,
        )
        outcomes = self._run_and_capture_outcomes(pytester)
        assert outcomes == {}


class TestCascadeSkipFixtureIntegration:
    """#592/#594: the real ``_skip_if_ide_launch_did_not_pass`` autouse fixture from
    ``test_ide_extensions.py``, exercised end to end via ``pytester``.

    Nothing in the selftest or product suite runs this fixture otherwise, so a
    break in it (e.g. a stale stash key, a flipped skip condition) would go
    undetected -- see the "cascade skip" section of ``conftest.py``. The fixture
    is imported from its real module rather than reimplemented: pytest_bdd's
    ``@scenario`` decorator only resolves (it needs an active pytest config on
    ``CONFIG_STACK``) inside a live pytest session, which ``runpytest_inprocess``
    provides, so this must run through pytester rather than a bare import.
    """

    def _make_conftest(self, pytester):
        # Delegate to the real hook that records launch outcomes into the stash
        # the fixture reads back from -- same wiring as
        # TestIdeLaunchOutcomeHookIntegration above.
        pytester.makeconftest(
            """
            from vip_tests.workbench import conftest as wb

            pytest_runtest_makereport = wb.pytest_runtest_makereport
            """
        )

    def _setup_report(self, result, test_name: str):
        reports = result.reprec.getreports("pytest_runtest_logreport")
        return next(r for r in reports if r.when == "setup" and r.nodeid.endswith(f"::{test_name}"))

    def test_extension_scenario_skips_when_launch_did_not_pass(self, pytester):
        self._make_conftest(pytester)
        # "test_ide_launch.py" sorts before "test_zz_extensions.py" so the launch
        # test's outcome is recorded before the extension test's setup runs --
        # in the real suite that ordering comes from hybrid xdist grouping plus
        # pytest-order, which pytester's isolated rootdir does not apply.
        pytester.makepyfile(
            test_ide_launch="""
            import pytest

            @pytest.mark.jupyter
            def test_launch_jupyter():
                assert False, "boom"
            """,
            test_zz_extensions="""
            from vip_tests.workbench.test_ide_extensions import _skip_if_ide_launch_did_not_pass
            import pytest

            @pytest.mark.jupyter
            def test_jupyterlab_extensions():
                pass
            """,
        )
        result = pytester.runpytest_inprocess()
        result.assert_outcomes(failed=1, skipped=1)
        report = self._setup_report(result, "test_jupyterlab_extensions")
        assert report.skipped
        assert "JupyterLab launch did not pass (failed)" in str(report.longrepr)

    def test_extension_scenario_runs_when_launch_passed(self, pytester):
        self._make_conftest(pytester)
        pytester.makepyfile(
            test_ide_launch="""
            import pytest

            @pytest.mark.jupyter
            def test_launch_jupyter():
                pass
            """,
            test_zz_extensions="""
            from vip_tests.workbench.test_ide_extensions import _skip_if_ide_launch_did_not_pass
            import pytest

            @pytest.mark.jupyter
            def test_jupyterlab_extensions():
                pass
            """,
        )
        result = pytester.runpytest_inprocess()
        # Both pass: the recorded "passed" launch outcome means the fixture's
        # "absence or passed means run" rule leaves the extension test alone.
        result.assert_outcomes(passed=2)

    def test_multiple_ide_markers_raise_usage_error(self, pytester):
        self._make_conftest(pytester)
        pytester.makepyfile(
            test_zz_extensions="""
            from vip_tests.workbench.test_ide_extensions import _skip_if_ide_launch_did_not_pass
            import pytest

            @pytest.mark.jupyter
            @pytest.mark.positron
            def test_two_ide_markers():
                pass
            """,
        )
        result = pytester.runpytest_inprocess()
        result.assert_outcomes(errors=1)
        result.stdout.fnmatch_lines(["*UsageError*Expected exactly one IDE marker*"])


class TestRealMarkerMechanics:
    """Guard the assumption the fakes above cannot: that the hook's strip + add_marker
    sequence is actually visible to pytest-xdist, which reads xdist_group via
    ``get_closest_marker`` and concatenates *every* xdist_group mark it finds via
    ``iter_markers``. Exercised on a real pytest ``Item``, not a fake.
    """

    def test_regroup_wins_via_get_closest_marker_and_leaves_no_duplicate(self, pytester):
        # Disable the vip plugin for the nested collection so its own _assign_xdist_group
        # cannot add a group and obscure the mechanic under test.
        modcol = pytester.getmodulecol("def test_x(): pass", configargs=["-p", "no:vip"])
        (item,) = pytester.genitems([modcol])
        # Simulate a pre-existing group, then apply exactly the hook's two operations.
        item.add_marker(pytest.mark.xdist_group("workbench"))
        item.own_markers = [m for m in item.own_markers if m.name != "xdist_group"]
        item.add_marker(pytest.mark.xdist_group("workbench_packages"))

        # get_closest_marker is the path LoadGroupScheduling reads — it must see the new group.
        marker = item.get_closest_marker("xdist_group")
        assert marker is not None
        assert marker.args == ("workbench_packages",)
        # And no leftover duplicate, or xdist would glue both names into one composite group.
        groups = [m.args[0] for m in item.iter_markers("xdist_group")]
        assert groups == ["workbench_packages"]


class TestPerWorkerUsername:
    """Workbench throttles repeat sign-ins by one user, so parallel CI gives each worker its own."""

    def test_opt_in_suffixes_the_worker_id(self, monkeypatch):
        from vip_tests.workbench.naming import worker_username

        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw2")
        monkeypatch.setenv("VIP_TEST_USERNAME_PER_WORKER", "1")
        assert worker_username("testuser") == "testuser-gw2"

    @pytest.mark.parametrize(
        ("worker", "flag", "base"),
        [
            ("gw2", None, "testuser"),  # not opted in: customers keep their one account
            ("gw2", "0", "testuser"),
            (None, "1", "testuser"),  # serial run: no worker to suffix
            ("gw2", "1", ""),  # no configured user: nothing to derive from
        ],
        ids=["no-flag", "flag-off", "serial", "no-base"],
    )
    def test_base_username_is_kept_otherwise(self, monkeypatch, worker, flag, base):
        from vip_tests.workbench.naming import worker_username

        for name, value in (
            ("PYTEST_XDIST_WORKER", worker),
            ("VIP_TEST_USERNAME_PER_WORKER", flag),
        ):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        assert worker_username(base) == base

    def test_login_retry_waits_out_the_sign_in_throttle(self):
        import inspect

        # Workbench's auth-sign-in-throttle-seconds defaults to 5; a shorter wait retries into it.
        default = inspect.signature(login.workbench_login).parameters["retry_delay"].default
        assert default > 5


class TestXdistSeesVipGroups:
    """xdist reads ``xdist_group`` in its own collection hook, so VIP's must run first."""

    def test_directory_group_keeps_its_tests_on_one_worker(self, pytester):
        pytester.makefile(".toml", vip='[general]\ndeployment_name = "Selftest"')
        out = pytester.path / "workers.txt"
        pytester.mkdir("workbench")
        pytester.path.joinpath("workbench", "test_grouped.py").write_text(
            "import os, pytest\n"
            "@pytest.mark.parametrize('i', range(6))\n"
            "def test_where(i, request):\n"
            f"    with open({str(out)!r}, 'a', encoding='utf-8') as f:\n"
            "        worker = os.environ['PYTEST_XDIST_WORKER']\n"
            "        f.write(worker + ' ' + request.node.nodeid + '\\n')\n",
            encoding="utf-8",
        )
        result = pytester.runpytest("--vip-config=vip.toml", "-n", "3", "--dist", "loadgroup")
        result.assert_outcomes(passed=6)

        rows = [line.split(" ", 1) for line in out.read_text(encoding="utf-8").splitlines()]
        assert all(nodeid.endswith("@workbench") for _, nodeid in rows), rows
        assert len({worker for worker, _ in rows}) == 1, rows


_BARRIER_CONFTEST = """
import pytest
from vip_tests.workbench.barrier import mark_worker_done

@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session):
    mark_worker_done(session.config)
"""


class TestSignoutBarrier:
    """Sign-out must start only after every other worker is done, not merely be queued last."""

    def test_last_group_waits_for_the_other_worker(self, pytester):
        pytester.makefile(".toml", vip='[general]\ndeployment_name = "Selftest"')
        pytester.makeconftest(_BARRIER_CONFTEST)
        busy_end = pytester.path / "busy_end.txt"
        signout_start = pytester.path / "signout_start.txt"
        pytester.makepyfile(
            test_barrier=(
                "import time, pytest\n"
                "from vip_tests.workbench.barrier import wait_for_other_workers\n"
                "@pytest.mark.xdist_group('busy')\n"
                "def test_busy():\n"
                "    time.sleep(3)\n"
                f"    open({str(busy_end)!r}, 'w', encoding='utf-8').write(str(time.time()))\n"
                "@pytest.mark.xdist_group('signout')\n"
                "def test_signout(request):\n"
                "    assert wait_for_other_workers(request.config, 60, poll_interval=0.1) == []\n"
                f"    open({str(signout_start)!r}, 'w', encoding='utf-8').write(str(time.time()))\n"
            )
        )
        result = pytester.runpytest("--vip-config=vip.toml", "-n", "2", "--dist", "loadgroup")
        result.assert_outcomes(passed=2)

        # loadgroup hands each worker one group at the start, so without the barrier sign-out
        # would begin while the busy group is still sleeping.
        started = float(signout_start.read_text(encoding="utf-8"))
        assert started >= float(busy_end.read_text(encoding="utf-8"))

    @pytest.fixture
    def worker_gw0(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "2")
        option = type("Option", (), {"basetemp": str(tmp_path / "popen-gw0")})()
        return type("Config", (), {"option": option})()

    def test_returns_workers_still_running_at_timeout(self, worker_gw0):
        assert barrier.wait_for_other_workers(worker_gw0, 0, poll_interval=0) == ["gw1"]

    def test_returns_empty_once_the_others_report_done(self, worker_gw0, monkeypatch):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
        barrier.mark_worker_done(worker_gw0)
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        assert barrier.wait_for_other_workers(worker_gw0, 0, poll_interval=0) == []

    def test_serial_run_never_waits(self, worker_gw0, monkeypatch):
        monkeypatch.delenv("PYTEST_XDIST_WORKER")
        assert barrier.wait_for_other_workers(worker_gw0, 0, poll_interval=0) == []
