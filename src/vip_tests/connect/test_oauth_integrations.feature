@connect @if_applicable @api_auth
Feature: Connect OAuth integrations
  As a Posit Team administrator
  I want to verify that the OAuth integrations I configured exist and are reachable
  So that publishers can give their content access to external systems

  @proves_connect_oauth_integrations
  Scenario: Configured OAuth integrations exist and respond
    Given Connect is accessible at the configured URL
    And OAuth integrations are configured for Connect in vip.toml
    When I look up each configured OAuth integration
    Then every configured integration exists on Connect
    And every integration's endpoints respond
