# AgentGate

CI/CD release gate for LLM agents. See [docs/PRD.md](docs/PRD.md).

## Quickstart (Milestone 1)

```bash
cp .env.example .env   # then fill in keys in .env (never in .env.example)
make install
make up                # Postgres + pgvector and the API, both health-checked
make ingest            # load the synthetic Northwind Cloud KB
curl localhost:8000/health
make test              # unit tests (no network, no DB)
make test-integration  # needs `make up`; uses a separate agentgate_test database
```

The compose Postgres publishes on host port **5433** by default, so it doesn't clash with a locally installed Postgres. Override it with `AGENTGATE_DB_PORT`. Local tools connect with `DATABASE_URL=postgresql://agentgate:agentgate@localhost:5433/agentgate` (the default when `DATABASE_URL` is unset or blank).
