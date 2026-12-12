-- FinOps honesty: an extraction whose model has no configured pricing has
-- UNKNOWN cost, stored as NULL instead of a fabricated $0. The CHECK
-- (estimated_cost_usd >= 0) still passes for NULL, and SUM ignores NULLs;
-- metrics count these rows separately as unknown_cost_count.
ALTER TABLE ai_extractions ALTER COLUMN estimated_cost_usd DROP NOT NULL;
