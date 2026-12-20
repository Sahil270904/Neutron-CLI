-- Runs once on first container boot (docker-entrypoint-initdb.d).
-- pgvector must exist before SQLAlchemy creates the rag_documents table.
CREATE EXTENSION IF NOT EXISTS vector;
