@PLT-782 @KAI-33 @UC-BA-01 @BA-FS-01 @BA-F01 @cap-rework
Feature: PLT-BA cap rework PR #13: compile and runtime artifact .gitignore guardrails and free CI
  As the owner operating the PLT-BA delivery stream
  I want verified compile and runtime artifact .gitignore guardrails and free CI enforcement on PR #13
  So that build outputs, caches, and secret env files cannot leak into source control and Gate B passes

  @p0 @happy
  Scenario: Repository .gitignore enforces compile, runtime, and secret guardrails without shadowing tracked files
    Given the repository root contains ".gitignore" with guardrail markers
    When the gitignore guardrails validator audits the repository
    Then all required artifact patterns are ignored, allowlist exceptions stay unignored, and zero tracked files conflict

  @p0 @negative
  Scenario: A malformed or incomplete .gitignore fails closed with explicit findings
    Given a synthetic repository whose ".gitignore" omits required secret and build guardrails
    When the gitignore guardrails validator audits that repository
    Then it fails closed with explicit findings and non-zero status

  @p0 @ci
  Scenario: All workflow jobs select free CI runners by repository visibility and run the test suite
    Given the repository GitHub Actions workflows under ".github/workflows"
    When the workflow runner policy is evaluated for public and private visibility
    Then every job uses free ubuntu-latest when public, free self-hosted copur-free when private, and runs unit tests
