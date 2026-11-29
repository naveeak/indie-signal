# Data Model

Use PostgreSQL with SQLAlchemy and Alembic. Prefer normalised relational
tables and explicit foreign keys. Store model outputs as validated JSON
where useful, but keep core searchable entities relational.

## Tables

### sources

-   id (UUID, primary key)
-   url (unique canonical URL)
-   domain
-   publisher
-   source_type (news, official, think_tank, academic, dataset, social)
-   reliability_notes
-   created_at

### documents

-   id (UUID, primary key)
-   source_id (FK)
-   title
-   author
-   published_at (nullable)
-   retrieved_at
-   content_hash
-   extracted_text (nullable; apply sensible retention/size limits)
-   extraction_status
-   language
-   http_status
-   metadata_json
-   unique constraint on source_id + content_hash

### entities

-   id
-   canonical_name
-   entity_type (country, person, company, institution, technology,
    commodity, other)
-   country_code (nullable)
-   aliases_json

### signals

-   id
-   title
-   summary
-   category
-   first_seen_at
-   event_date (nullable)
-   significance_score
-   novelty_score
-   evidence_quality_score
-   strategic_relevance_score
-   connection_potential_score
-   underreported_score
-   total_rank_score
-   status (new, shortlisted, researched, rejected, saved)
-   assessment_json

### signal_documents

-   signal_id (FK)
-   document_id (FK)
-   relationship (primary, supporting, contradicting, context)
-   passage_or_excerpt
-   created_at

### signal_entities

-   signal_id (FK)
-   entity_id (FK)
-   relationship_description
-   confidence

### connections

-   id
-   signal_a_id (FK)
-   signal_b_id (FK)
-   explanation
-   evidence_summary
-   confidence_label (low, medium, high)
-   status (candidate, accepted, rejected)
-   created_at

### hypotheses

-   id
-   report_id (FK, nullable)
-   statement
-   explanation
-   supporting_evidence_json
-   contradictory_evidence_json
-   assumptions_json
-   missing_information_json
-   falsification_test
-   confidence_label
-   status (candidate, supported, weak, rejected, unresolved)
-   created_at

### predictions

-   id
-   hypothesis_id (FK)
-   prediction
-   measurable_outcome
-   time_horizon
-   review_date
-   confidence_label
-   status (open, confirmed, partly_confirmed, falsified, expired)
-   review_notes

### research_reports

-   id
-   title
-   executive_summary
-   body_markdown
-   created_at
-   status
-   model_metadata_json

### post_candidates

-   id
-   report_id (FK)
-   style (analytical, contrarian, concise)
-   post_text
-   source_links_json
-   editorial_status (draft, saved, rejected, approved)
-   created_at

### feedback

-   id
-   post_candidate_id (FK, nullable)
-   signal_id (FK, nullable)
-   decision
-   rating (nullable)
-   reason
-   created_at

### model_usage

-   id
-   provider
-   model
-   request_id
-   input_tokens
-   output_tokens
-   reported_cost_usd (nullable)
-   estimated_cost_usd (nullable)
-   cost_confidence (reported, estimated, unknown)
-   created_at

### job_runs

-   id
-   job_name
-   idempotency_key
-   status
-   started_at
-   finished_at
-   error_summary
-   metadata_json

## Important constraints

-   Use UTC timestamps in storage; convert to Asia/Kolkata only for
    display and schedules.
-   Keep `published_at` nullable. Never invent publication dates.
-   Keep `retrieved_at` separate from `published_at`.
-   Use unique canonical URLs and content hashes for deduplication.
-   Store evidence links at claim/report level, not only in a general
    bibliography.
-   Do not store private personal data from social profiles.
-   Define retention limits for extracted full text and logs.
-   Add indexes for dates, status, category, domain and foreign keys.
