@workbench @if_applicable @api_auth
Feature: Workbench OAuth integrations
  As a Posit Team administrator
  I want to know whether the OAuth integrations I configured on Workbench work
  So that users can reach external systems from their sessions

  Scenario: Configured OAuth integrations can be verified
    Given Workbench is configured in vip.toml
    And OAuth integrations are configured for Workbench in vip.toml
    Then VIP can verify the configured Workbench integrations
