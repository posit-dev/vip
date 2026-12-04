@connect @api_auth
Feature: Connect R and Python versions
  As a Posit Team administrator
  I want to verify that the expected R and Python versions are available
  So that content can be deployed with the correct runtime

  @proves_connect_r_versions
  Scenario: Expected R versions are available on Connect
    Given Connect is accessible at the configured URL
    And expected R versions are specified in vip.toml
    When I query Connect for available R versions
    Then all expected R versions are present

  @proves_connect_python_versions
  Scenario: Expected Python versions are available on Connect
    Given Connect is accessible at the configured URL
    And expected Python versions are specified in vip.toml
    When I query Connect for available Python versions
    Then all expected Python versions are present

  Scenario: Expected Quarto versions are available
    Given Connect is accessible at the configured URL
    When I query Connect for available Quarto versions
    Then at least one Quarto version is available
