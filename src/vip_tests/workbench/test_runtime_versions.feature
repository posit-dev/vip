@workbench
Feature: Workbench R and Python runtime versions
  As a Posit Team administrator
  I want to verify that a launched session runs the expected R and Python versions
  So that users get the correct runtime

  @proves_workbench_r_versions
  Scenario: Launched RStudio session reports an expected R version
    Given the user is logged in to Workbench
    And expected R versions are specified in vip.toml
    When the user starts a new RStudio session
    Then the session transitions to Active state
    And the RStudio console reports the expected R version
    And the session is cleaned up

  @proves_workbench_python_versions
  Scenario: Launched RStudio session can run each expected Python version
    Given the user is logged in to Workbench
    And expected Python versions are specified in vip.toml
    When the user starts a new RStudio session
    Then the session transitions to Active state
    And each expected Python version runs inside the session
    And the session is cleaned up
