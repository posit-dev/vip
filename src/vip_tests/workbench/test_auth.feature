@workbench
Feature: Workbench authentication
  As a Posit Team administrator
  I want to verify that users can log in to Workbench
  So that I know authentication is properly configured

  @proves_workbench_login
  Scenario: User can log in to Workbench via the web UI
    Given Workbench is accessible at the configured URL
    When a user navigates to the Workbench login page and enters valid credentials
    Then the Workbench homepage is displayed
    And the current user element is visible and non-empty in the header

  Scenario: Sign-in with a wrong password is rejected
    Given Workbench is accessible at the configured URL
    When a user enters a valid username with an incorrect password on the Workbench login page
    Then Workbench rejects the sign-in

  Scenario: User can sign out of Workbench
    Given Workbench is accessible and I am logged in
    When I sign out of Workbench
    Then I am redirected to the Workbench login page
