@package_manager
Feature: Package Manager repositories
  As a Posit Team administrator
  I want to verify that CRAN and PyPI mirrors are working
  So that R and Python packages can be installed from the correct source

  @proves_package_manager_serves_packages
  Scenario: CRAN mirror is accessible
    Given Package Manager is running
    When I query the CRAN repository for the "Matrix" package
    Then the package is found in the repository

  @proves_package_manager_serves_packages
  Scenario: PyPI mirror is accessible
    Given Package Manager is running
    When I query the PyPI repository for the "requests" package
    Then the package is found in the repository

  @proves_package_manager_serves_packages
  Scenario: Bioconductor mirror is accessible
    Given Package Manager is running
    When I query the Bioconductor repository for the "BiocGenerics" package
    Then the package is found in the repository

  @proves_package_manager_serves_packages
  Scenario: OpenVSX mirror is accessible
    Given Package Manager is running
    When I query the OpenVSX repository for the "golang.Go" extension
    Then the package is found in the repository

  Scenario: At least one repository is configured
    Given Package Manager is running
    When I list all repositories
    Then at least one repository exists
