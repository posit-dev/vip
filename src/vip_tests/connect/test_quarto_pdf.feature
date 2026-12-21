@connect @api_auth @slow
Feature: Connect Quarto PDF rendering
  As a Posit Team administrator
  I want to verify that Connect can render a Quarto document to PDF with LuaLaTeX
  So that I know the TeX installation works for the user Connect renders content as

  Scenario: Render a Quarto document to PDF with LuaLaTeX
    Given Connect is accessible at the configured URL
    When I create a VIP test content item named "vip-quarto-pdf-test"
    And I upload and deploy a Quarto PDF bundle that uses LuaLaTeX
    And I wait for the Quarto PDF render to complete
    Then the rendered output is a nonempty PDF
    And I clean up the test content
