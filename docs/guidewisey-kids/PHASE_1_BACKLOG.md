# Phase 1 implementation backlog

## Approved delivery policy
Owner authorized merging completed GuideWisey Kids PRs without manual review on 2026-12-10. Preserve required checks, branch protections, test evidence and isolated deployment. This does not authorize paid infrastructure or production deployments.

## Tasks
- [x] Merge initial documentation (PR #81).
- [x] Draft versioned public OpenAPI contract and eight locales.
- [ ] Create independent private repositories (current connector has no create-repository operation).
- [ ] Backend: implement GET /v1/health, /v1/locales, /v1/episodes; published-only filtering, bounded pagination, locale fallback and tests.
- [ ] Frontend: responsive public catalogue, independent locale selector, accessible loading/empty/error states; no sign-in.
- [ ] Studio: versioned episode manifest and deterministic preview rendering; local only.
- [ ] Assets: original character bible and license/provenance inventory.
- [ ] Independent CI and local integration tests; document actual results.

## Acceptance criteria
No public credentials, child personal data, unapproved media or tracking. Empty catalogue is valid until approved episodes exist. Frontend consumes the versioned API contract. No production changes or paid provisioning.
