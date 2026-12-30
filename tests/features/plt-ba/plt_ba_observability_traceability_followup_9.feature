@PLT-797 @UC-BA-01 @BA-FS-01 @BA-F01 @ba-mvp
Feature: Platform observability requirements traceability: input validation (follow-up 9)
  As the owner operating the PLT-BA delivery stream
  I want Platform observability requirements traceability: input validation (follow-up 9)
  So that Platform business architecture, service objectives, and operational recovery

  @p0 @happy
  Scenario: The service provides validation of malformed input for Platform observability requirements traceability
    Given the PLT-BA service domain follows choreography reference "docs/README.md"
    When a valid domain request for "PLT-797" is processed
    Then the operation completes atomically and records an auditable outcome
    And a schema-valid raw traceability payload for "PLT-797" parses and validates cleanly with zero state writes

  @p0 @negative
  Scenario: An observability requirement without a source or indicator is reported as incomplete
    Given a malformed or out-of-policy request for "PLT-797"
    When the PLT-BA domain validates the request
    Then it fails closed with an explicit error and zero state corruption
    And malformed raw traceability payloads are rejected fail-closed with zero state corruption
