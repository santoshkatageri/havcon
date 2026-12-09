-- Milestone 1: Unified PostgreSQL Schema (JSONB + pgvector + pgmq)
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- pgmq may be installed either as a packaged extension or via the upstream plain-SQL script.
DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS pgmq;
EXCEPTION
    WHEN undefined_file THEN
        RAISE NOTICE 'pgmq extension artifact is not installed; assuming pgmq schema/functions were installed via SQL script.';
END
$$;

-- Native queue for human-in-the-loop remediation approvals
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.routines
        WHERE routine_schema = 'pgmq' AND routine_name = 'list_queues'
    ) THEN
        IF NOT EXISTS (
            SELECT 1
            FROM pgmq.list_queues()
            WHERE queue_name = 'remediation_approvals'
        ) THEN
            PERFORM pgmq.create('remediation_approvals');
        END IF;
    END IF;
END
$$;

-- Immutable audit trail for every LLM decision, tool call, and human approval
CREATE TABLE IF NOT EXISTS audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    thread_id TEXT NOT NULL,
    actor TEXT NOT NULL,              -- 'supervisor', 'devops_agent', 'finops_agent', or 'user:<slack_id>'
    action_type TEXT NOT NULL,        -- 'tool_call', 'proposal_created', 'approved', 'rejected', 'pr_opened'
    payload JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_thread_id ON audit_logs(thread_id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at ON audit_logs(created_at DESC);

-- Vector memory for past incident triage and runbooks
CREATE TABLE IF NOT EXISTS incident_memory (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    namespace TEXT NOT NULL,
    workload_name TEXT NOT NULL,
    summary TEXT NOT NULL,
    monthly_cost_impact NUMERIC(10, 2) DEFAULT 0.00,
    embedding vector(1536),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
