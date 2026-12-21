@workbench @slow
Feature: Quarto PDF rendering in a Workbench session
  As a Posit Team administrator
  I want to verify that a user can render a Quarto document to PDF with LuaLaTeX
  So that a TeX install the user cannot write to is caught before users hit it

  Scenario: User renders a Quarto document to PDF with LuaLaTeX
    Given the user is logged in to Workbench
    When the user starts an RStudio session
    And the user renders a Quarto document to PDF with LuaLaTeX
    Then the render succeeds and produces a nonempty PDF
    And the session is cleaned up
