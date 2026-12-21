@connect @api_auth @slow
Feature: Connect scheduled content
  As a Posit Team administrator
  I want to verify that Connect runs scheduled content
  So that I know recurring reports will refresh on time

  Scenario: A scheduled report is rendered again on its own
    Given Connect is accessible at the configured URL
    When I create a VIP test content item named "vip-scheduled-test"
    And I deploy a minimal Quarto report and wait for it to render
    And I give the report a one-minute schedule
    Then a new rendering of the report appears within three minutes
    And I remove the schedule and the test content
