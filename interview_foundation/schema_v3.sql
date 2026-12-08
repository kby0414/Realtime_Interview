ALTER TABLE document_chunks ADD COLUMN chunking_profile TEXT;
ALTER TABLE document_chunks ADD COLUMN chunk_index INTEGER CHECK (chunk_index >= 0);
ALTER TABLE document_chunks ADD COLUMN section TEXT;
ALTER TABLE document_chunks ADD COLUMN start_offset INTEGER CHECK (start_offset >= 0);
ALTER TABLE document_chunks ADD COLUMN end_offset INTEGER CHECK (end_offset > start_offset);
ALTER TABLE document_chunks ADD COLUMN overlap_tokens INTEGER CHECK (overlap_tokens >= 0);
ALTER TABLE document_chunks ADD COLUMN token_count INTEGER CHECK (token_count > 0);
ALTER TABLE document_chunks ADD COLUMN content_hash TEXT CHECK (length(content_hash) = 64);
ALTER TABLE document_chunks ADD COLUMN search_text TEXT;
ALTER TABLE document_chunks ADD COLUMN keyword_text TEXT;

CREATE UNIQUE INDEX document_chunk_profiles ON document_chunks(
    document_id, document_version, chunking_profile, chunk_index
) WHERE chunking_profile IS NOT NULL;

CREATE VIRTUAL TABLE document_keywords_fts USING fts5(
    keyword_text, content='document_chunks', content_rowid='id', tokenize='unicode61'
);

CREATE TRIGGER document_keywords_ai AFTER INSERT ON document_chunks WHEN new.keyword_text IS NOT NULL BEGIN
    INSERT INTO document_keywords_fts(rowid, keyword_text) VALUES (new.id, new.keyword_text);
END;

CREATE TRIGGER document_keywords_ad AFTER DELETE ON document_chunks WHEN old.keyword_text IS NOT NULL BEGIN
    INSERT INTO document_keywords_fts(document_keywords_fts, rowid, keyword_text)
    VALUES ('delete', old.id, old.keyword_text);
END;

CREATE TRIGGER document_keywords_au AFTER UPDATE ON document_chunks BEGIN
    INSERT INTO document_keywords_fts(document_keywords_fts, rowid, keyword_text)
    SELECT 'delete', old.id, old.keyword_text WHERE old.keyword_text IS NOT NULL;
    INSERT INTO document_keywords_fts(rowid, keyword_text)
    SELECT new.id, new.keyword_text WHERE new.keyword_text IS NOT NULL;
END;

CREATE TABLE rag_index_state (
    document_id TEXT NOT NULL,
    document_version INTEGER NOT NULL,
    index_profile TEXT NOT NULL,
    chunking_profile TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    embedding_dimensions INTEGER NOT NULL CHECK (embedding_dimensions > 0),
    expected_chunks INTEGER NOT NULL CHECK (expected_chunks > 0),
    keyword_status TEXT NOT NULL CHECK (keyword_status = 'indexed'),
    vector_status TEXT NOT NULL CHECK (vector_status IN ('pending','indexing','indexed','failed')),
    error_code TEXT,
    lease_token TEXT,
    lease_until REAL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (document_id, document_version, index_profile),
    FOREIGN KEY (document_id, document_version) REFERENCES document_versions(document_id, version),
    CHECK ((lease_token IS NULL) = (lease_until IS NULL))
);

CREATE TABLE rag_embedding_cache (
    index_profile TEXT NOT NULL,
    chunk_id TEXT NOT NULL REFERENCES document_chunks(chunk_id),
    content_hash TEXT NOT NULL CHECK (length(content_hash) = 64),
    vector BLOB NOT NULL,
    PRIMARY KEY (index_profile, chunk_id)
);
