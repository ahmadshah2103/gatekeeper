# Standing check sources

Starting points for G09. Prefer the spec or the mature tool's own docs for the exact topic, and cite what you used.

- Telemetry: OpenTelemetry, recording errors (retried or handled errors are not failures of the operation): https://opentelemetry.io/docs/specs/semconv/general/recording-errors/ ; metrics guidelines: https://opentelemetry.io/docs/specs/otel/metrics/supplementary-guidelines/ ; GenAI conventions: https://opentelemetry.io/docs/specs/semconv/gen-ai/
- Alarms and metrics: Google SRE, symptoms versus causes: https://sre.google/sre-book/monitoring-distributed-systems/ ; CloudWatch missing data: https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/alarms-and-missing-data.html ; Prometheus naming and labels: https://prometheus.io/docs/practices/naming/ , https://prometheus.io/docs/practices/instrumentation/
- Billing and retries: Stripe idempotent requests: https://docs.stripe.com/api/idempotent_requests
- Money: Fowler, Money pattern: https://martinfowler.com/eaaCatalog/money.html
- Data integrity under concurrency: PostgreSQL transaction isolation: https://www.postgresql.org/docs/current/transaction-iso.html
- Auth and security: OWASP ASVS 5.0.0 (cite as `v5.0.0-<id>`): https://owasp.org/www-project-application-security-verification-standard/ ; OWASP Top 10:2025: https://owasp.org/Top10/2025/ ; API Security Top 10 2023: https://owasp.org/API-Security/editions/2023/en/0x11-t10/
- Security proof model: Cloudflare security-audit skill: https://github.com/cloudflare/security-audit-skill ; Trail of Bits insecure-defaults and fp-check: https://github.com/trailofbits/skills ; Anthropic security-review prompt: https://github.com/anthropics/claude-code-security-review
- LLM and agents: OWASP LLM Top 10 2025: https://genai.owasp.org/llm-top-10/ ; Agentic Top 10 2026: https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/
- Next.js security model: https://nextjs.org/blog/security-nextjs-server-components-actions
