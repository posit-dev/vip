@connect
Feature: Connect OAuth token exchange
  As a content publisher
  I want my content to obtain the viewer's OAuth access token from Connect
  So that it can call external systems on the viewer's behalf

  @proves_connect_oauth_token_exchange
  Scenario: A viewer's OAuth access token reaches content
    Given Connect is accessible at the configured URL
    And a token exchange is configured in vip.toml
    And a custom Viewer OAuth integration is registered on Connect
    When a content item that requests the viewer's access token is deployed
    And I sign in to the integration as the test user
    And I open the content item
    Then the content item receives an OAuth access token
