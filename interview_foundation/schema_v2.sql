ALTER TABLE document_versions ADD COLUMN raw_format TEXT CHECK (raw_format IN ('html', 'text'));
ALTER TABLE document_versions ADD COLUMN extracted_text TEXT;
ALTER TABLE document_versions ADD COLUMN processed_text TEXT;
ALTER TABLE document_versions ADD COLUMN content_hash TEXT CHECK (length(content_hash) = 64);
ALTER TABLE document_versions ADD COLUMN structured_json TEXT CHECK (json_valid(structured_json));
ALTER TABLE document_versions ADD COLUMN source_kind TEXT CHECK (
    source_kind IN ('public_posting', 'user_input', 'company_about', 'company_services', 'professional_knowledge')
);
ALTER TABLE document_versions ADD COLUMN validation_status TEXT CHECK (
    validation_status IN ('format_validated', 'needs_review')
);
ALTER TABLE document_versions ADD COLUMN index_status TEXT CHECK (index_status IN ('pending', 'indexed', 'failed'));

CREATE TABLE posting_collections (
    id TEXT PRIMARY KEY NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('public_posting', 'user_input')),
    requested_url TEXT,
    resolved_url TEXT,
    collected_at TEXT NOT NULL,
    document_id TEXT,
    document_version INTEGER,
    collection_status TEXT NOT NULL CHECK (collection_status IN ('collected', 'failed')),
    validation_status TEXT NOT NULL CHECK (validation_status IN ('format_validated', 'needs_review', 'not_validated')),
    detail_code TEXT,
    review_json TEXT CHECK (json_valid(review_json)),
    reused_version INTEGER NOT NULL DEFAULT 0 CHECK (reused_version IN (0, 1)),
    FOREIGN KEY (document_id, document_version) REFERENCES document_versions(document_id, version),
    CHECK ((document_id IS NULL) = (document_version IS NULL)),
    CHECK (collection_status <> 'failed' OR (document_id IS NULL AND validation_status = 'not_validated')),
    CHECK (reused_version = 0 OR document_id IS NOT NULL)
);

CREATE INDEX posting_collections_recent ON posting_collections(collected_at DESC, id);
CREATE INDEX posting_collections_document ON posting_collections(document_id, document_version);
