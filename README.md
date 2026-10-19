# fintechbankx-platform-observability-sre-operations

Bu repository, FinTechBankX DDD/EDA dönüşümünde **svc-obs-sre** servis yetkinliğinin kaynak kodunu, kontratlarını ve operasyonel guardrail'lerini içerir.

## Sorumluluk ve Sahiplik
| Alan | Değer |
|---|---|
| Organizasyon Modeli | Spotify Model (Tribe/Squad) |
| Tribe | Platform & Enablement Tribe |
| Squad | Observability and SRE Squad |
| Repo Kümesi (Capability) | platform |
| Service ID | svc-obs-sre |
| Bounded Context | observability_sre |
| Wave | 0 |
| Mimari Yaklaşım | DDD + Hexagonal + Event-Driven |

## Sorumluluk Sınırları
- Bu repo kendi bounded context domain modelinin tek yetkili sahibidir.
- Domain kuralları altyapıdan bağımsız tutulur; entegrasyonlar port/adapter katmanında yönetilir.
- API/Event kontratları geriye dönük uyumluluk kontrolleri ile korunur.
- Güvenlik guardrail'leri (mTLS, token doğrulama, idempotency, log hijyeni) CI/CD ile zorlanır.

## Kapsam
### In Scope
- observability_sre bağlamına ait uygulama kodu, testler ve otomasyon.
- Bu servise ait OpenAPI/AsyncAPI veya şema artefaktları.
- Bu servisin çalışma zamanı operasyonları (gözlemlenebilirlik, release, rollback).

### Out of Scope
- Diğer bounded context'lerin iş kuralları ve veri sahipliği.
- Paylaşımlı DB anti-pattern'i; cross-context doğrudan tablo erişimi.
- Platform dışı gizli bilgi/anahtar yönetimi (merkezi policy dışında local hardcode).

## What this repository provides (Proposed)

Deployable observability and SRE assets for namespace `observability` on the FinTechBankX EKS clusters
(dev, staging, prod; region me-central-1). Status is **Proposed** until the Observability and SRE Squad
releases it; nothing here has been applied to a cluster. Details:
[docs/observability/PLATFORM_OBSERVABILITY.md](docs/observability/PLATFORM_OBSERVABILITY.md).

| Area | Path |
|---|---|
| Pinned charts and environments (kube-prometheus-stack, Loki, Tempo, OTel Collector agent + gateway, Grafana) | [deploy/helmfile.yaml.gotmpl](deploy/helmfile.yaml.gotmpl), [deploy/values](deploy/values), [deploy/environments](deploy/environments) |
| Namespace, ExternalSecrets, monitors, PrometheusRules, dashboards, YACE | [deploy/kustomize](deploy/kustomize) |
| SLO definitions (Sloth) | [slo](slo) |
| Prometheus rules and promtool unit tests | [prometheus/rules](prometheus/rules), [prometheus/tests](prometheus/tests) |
| Runbooks, one per alert | [docs/runbooks](docs/runbooks/README.md) |
| Resilience drills | [scripts/operations/drills](scripts/operations/drills) |
| Validation (local and CI) | [scripts/validate/validate-all.sh](scripts/validate/validate-all.sh), [.github/workflows/observability-validation.yml](.github/workflows/observability-validation.yml) |

### How a service is onboarded

A service chart that follows the platform contract needs nothing extra: pods labelled
`fintechbankx.io/service-id=<service id>` with the `prometheus.io/*` annotations for the management port 8081
are scraped through Istio merged metrics and get a `service_id` label on every series; traces and OTLP logs go
to `otel-collector.observability.svc.cluster.local:4317` (gRPC) or `:4318` (HTTP). To get SLO alerts, add
`slo/<service id>.yaml` and run `scripts/rules/generate.sh`.

### Validate locally

```bash
scripts/ci/install-tools.sh build/tools/bin && export PATH="$PWD/build/tools/bin:$PATH"
scripts/validate/validate-all.sh all
```

## Mühendislik Standartları
- **TDD öncelikli** geliştirme, birim test + entegrasyon testi.
- **Clean Architecture**: Domain katmanı framework bağımsız.
- **12-Factor** ve environment-driven configuration.
- **FAPI odaklı güvenlik** (OIDC/OAuth2, mTLS, DPoP gereksinimleri ilgili servislerde).
- **PII güvenliği**: loglarda maskeleme, secret'ların source/env içine yazılmaması.

## Branching ve Release Akışı
- Uzun ömürlü branch'ler: `main`, `dev`, `staging`, `local`.
- Feature branch kuralı: `codex/<kisa-aciklama>`.
- Release yaklaşımı: PR + required status checks + tag tabanlı sürümleme.

## Dokümantasyon ve Referanslar
- [Enterprise Architecture Hub](https://github.com/COPUR/fintechbankx-governance-architecture-enablement-enterprise-architecture)
- [Secure Microservices Architecture](https://github.com/COPUR/fintechbankx-governance-architecture-enablement-enterprise-architecture/blob/main/docs/architecture/overview/SECURE_MICROSERVICES_ARCHITECTURE.md)
- [Service Data Ownership Matrix](https://github.com/COPUR/fintechbankx-governance-architecture-enablement-enterprise-architecture/blob/main/docs/enterprisearchitecture/implementation-development/SERVICE_DATA_OWNERSHIP_MATRIX.md)
- [Service API Contracts Index](https://github.com/COPUR/fintechbankx-governance-architecture-enablement-enterprise-architecture/blob/main/docs/enterprisearchitecture/implementation-development/SERVICE_API_CONTRACTS_INDEX.md)
- [Transformation Plan](https://github.com/COPUR/fintechbankx-governance-architecture-enablement-enterprise-architecture/blob/main/docs/enterprisearchitecture/implementation-development/MICROSERVICES_TRANSFORMATION_PLAN.md)
- [Capability Map (PUML)](https://github.com/COPUR/fintechbankx-governance-architecture-enablement-enterprise-architecture/blob/main/docs/puml/service-mesh/enterprise-capability-map.puml)
- [Bu Repo Dokümantasyonu](./docs)

## Güvenlik ve Uyumluluk Notları
- Gerçek secret değerleri repo veya `.env` içinde tutulmaz.
- Secret üretim/rotasyon olayları merkezi log/SIEM'e taşınır.
- CI pipeline, anonimlik ve local-path sızıntısı kontrollerini bloklayıcı olarak çalıştırır.

## Katkı
- Katkı süreci için `CONTRIBUTING.md` ve squad runbook'ları izlenmelidir.
- PR'larda mimari kararlar ADR veya backlog referansı ile ilişkilendirilmelidir.

<!-- cell-architecture-start -->
## Cell-Based Architecture

This repository participates in the FinTechBankX cell-based resilience program.

- Plan: docs/architecture/CELL_BASED_ARCHITECTURE_IMPLEMENTATION_PLAN.md
- Backlog: docs/project-management/CELL_ARCHITECTURE_BACKLOG_BOARD.md
<!-- cell-architecture-end -->
