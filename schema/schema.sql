-- PostgreSQL schema for the Poster conference system
-- Converted from schema.sql (MySQL) to PostgreSQL

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE administration (
    username    TEXT,
    password    TEXT,
    updated     TIMESTAMPTZ NOT NULL
);

CREATE TABLE "user" (
    uid         SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    username    TEXT NOT NULL UNIQUE,
    email       TEXT NOT NULL UNIQUE,
    password    TEXT NOT NULL,
    superuser   BOOLEAN NOT NULL DEFAULT FALSE,
    pwd_updated TIMESTAMPTZ NOT NULL,    -- track quarterly change requirement
    printable   INTEGER NOT NULL DEFAULT 0 CHECK (printable >= 0), -- unused poster credits
    recovery    TIMESTAMPTZ,
    created     TIMESTAMPTZ NOT NULL,
    updated     TIMESTAMPTZ NOT NULL,
    verified    TIMESTAMPTZ              -- null = unverified
);

CREATE INDEX idx_user_verified ON "user" (verified) WHERE verified IS NULL;
CREATE INDEX idx_user_lower_email ON "user" (lower(email));
CREATE INDEX idx_user_lower_username ON "user" (lower(username));

CREATE TABLE conference (
   cid           SERIAL PRIMARY KEY,
   name          TEXT NOT NULL,
   description   TEXT NOT NULL,
   url           TEXT,
   starts        TIMESTAMPTZ NOT NULL,
   ends          TIMESTAMPTZ NOT NULL,
   location      TEXT NOT NULL,
   latitude      REAL,
   longitude     REAL,
   administrator TEXT NOT NULL,
   password      TEXT NOT NULL,
   notify        TEXT NOT NULL -- when new poster aded to conference
                 CHECK (notify IN ('never','immediately','hourly','daily',
                       'sunday','monday','tuesday','wednesday',
                       'thursday','friday','saturday')),
   details       JSONB,
   verified      TIMESTAMPTZ,
   created       TIMESTAMPTZ NOT NULL,
   updated       TIMESTAMPTZ NOT NULL,
   authorized    TIMESTAMPTZ,
   hidden        TIMESTAMPTZ,      -- null = visible
   hideafter     INTEGER NOT NULL CHECK (hideafter IN (0, 1)),
   search_vector tsvector,
   embedding     vector(1536)
);

CREATE INDEX idx_conference_starts ON conference (starts);
CREATE INDEX idx_conference_ends ON conference (ends);
CREATE INDEX idx_conference_hidden ON conference (hidden) WHERE hidden IS NULL;
CREATE INDEX idx_conference_verified ON conference (verified) WHERE verified IS NULL;
CREATE INDEX idx_conference_search_vector ON conference USING gin(search_vector);
CREATE INDEX idx_conference_embedding_ivfflat ON conference
    USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE TYPE extent AS ENUM ('or more', 'exactly', 'or fewer');
CREATE TYPE eligibility AS ENUM ('student', 'academic', 'professional', 'general');
-- Student is coming from primary education science fairs
-- Academic is coming from higher education institutions
-- Professional is coming from industry professionals
-- General is open to everyone

CREATE TABLE pricing (
    prid          SERIAL PRIMARY KEY,
    name          TEXT NOT NULL, -- name of the pricing plan
    description   TEXT NOT NULL, -- description of the pricing plan
    eligibility   ELIGIBILITY NOT NULL, -- eligibility criteria for the pricing plan
    downloads     SMALLINT NOT NULL CHECK (downloads BETWEEN 0 AND 500), -- downloads per poster; 0 = unlimited
    posters       SMALLINT NOT NULL CHECK (posters > 0), -- poster credits included
    extent        EXTENT NOT NULL,
    price         NUMERIC(10,2) NOT NULL CHECK (price >= 0), -- price for the given number of downloads
    referred      NUMERIC(10,2) NOT NULL CHECK (referred >= 0), -- price for referred customers; 0 = no referral discount
    referrals     SMALLINT NOT NULL CHECK (referrals >= -1), -- number of referrals allowed; 0 = no referrals allowed; -1 = unlimited
    scope         TEXT NOT NULL CHECK (scope IN ('global', 'conference')), -- scope of the pricing plan
    cid           INTEGER REFERENCES conference(cid) ON DELETE CASCADE,
    begins        TIMESTAMPTZ NOT NULL, -- start time for the pricing period
    ends          TIMESTAMPTZ, -- end time for the pricing period
    extended      TIMESTAMPTZ, -- end time for the extended pricing period
    successor     INTEGER REFERENCES pricing(prid) ON DELETE SET NULL,
    CHECK ((scope = 'global' AND cid IS NULL) OR (scope = 'conference' AND cid IS NOT NULL))
);

CREATE INDEX idx_pricing_prid ON pricing (prid);
CREATE INDEX idx_pricing_begins ON pricing (begins);
CREATE INDEX idx_pricing_ends ON pricing (ends);
CREATE INDEX idx_pricing_extended ON pricing (extended);
CREATE INDEX idx_pricing_successor ON pricing (successor);
CREATE INDEX idx_pricing_extent ON pricing (extent);

INSERT INTO pricing (name, description, eligibility, downloads, posters, extent, price, referred, referrals, scope, begins, ends)
VALUES ('Per poster', 'Default pricing plan', 'general', 0, 1, 'or more', 29.95, 19.95, -1, 'global', NOW(), NOW() + INTERVAL '1 year'),
       ('Student Plan', 'For elementary science fairs', 'student', 0, 1, 'exactly', 14.95, 9.95, 2, 'global', NOW(), NOW() + INTERVAL '1 year'),
       ('3-4-2 Plan', 'Three posters for the price of two', 'general', 0, 3, 'or more', 59.95, 0.00, 3, 'global', NOW(), NOW() + INTERVAL '1 year'),
       ('Ten Posters Plan', 'Ten posters for the price of eight', 'general', 0, 10, 'or more', 99.95, 0.00, 5, 'global', NOW(), NOW() + INTERVAL '1 year');
CREATE TABLE campaign (
    camid        SERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    description  TEXT,
    discount     NUMERIC(10, 2) NOT NULL,
    pricepctg    BOOLEAN NOT NULL, -- indicates if the discount is a percentage (true) off customer's current price or a fixed amount (false)
    usage_limit  INTEGER DEFAULT NULL,
    used         INTEGER DEFAULT 0,
    begins       TIMESTAMPTZ NOT NULL,
    ends         TIMESTAMPTZ,
    created      TIMESTAMPTZ NOT NULL,
    updated      TIMESTAMPTZ
);

CREATE INDEX idx_campaign_camid ON campaign (camid);
CREATE INDEX idx_campaign_begins ON campaign (begins);
CREATE INDEX idx_campaign_ends ON campaign (ends);
CREATE INDEX idx_campaign_created ON campaign (created);
CREATE INDEX idx_campaign_updated ON campaign (updated);
CREATE INDEX idx_campaign_usage_limit ON campaign (usage_limit);

CREATE TABLE poster (
    pid          SERIAL PRIMARY KEY,
    cid          INTEGER REFERENCES conference(cid),
    uid          INTEGER REFERENCES "user"(uid) ON DELETE SET NULL,
    resumption   TEXT,
    logo         BYTEA,
    logotype     TEXT,        -- type of the logo (e.g., 'png', 'jpg', 'svg')
    width        DOUBLE PRECISION DEFAULT NULL,
    height       DOUBLE PRECISION DEFAULT NULL,
    units        TEXT NOT NULL DEFAULT 'cm' CHECK (units IN ('cm', 'mm', 'in')),
    description  TEXT,
    moreinfo     TEXT,
    moreinfopng  BYTEA,
    template     TEXT,
    theme        TEXT,
    fonts        TEXT,         -- name of the font set used in the poster
    searchable   INTEGER NOT NULL DEFAULT 0 CHECK (searchable IN (0, 1)),
    attributes   JSONB NOT NULL DEFAULT
        '{"listSpacing": 1.5, "sentenceSeparation": 1.5, "lineSpacing": 1.5, "sideMargins": 1.0}'::jsonb,
    created      TIMESTAMPTZ NOT NULL,
    updated      TIMESTAMPTZ,
    search_vector tsvector,
    embedding    vector(1536)
);

CREATE INDEX idx_poster_uid ON poster (uid);
CREATE INDEX idx_poster_cid ON poster (cid);
CREATE INDEX idx_poster_searchable ON poster (searchable) WHERE searchable = 1;

CREATE TABLE coupon (
    cpid         SERIAL PRIMARY KEY,
    camid        INTEGER REFERENCES campaign(camid) ON DELETE CASCADE,
    pid          INTEGER REFERENCES poster(pid) ON DELETE CASCADE,
    code         TEXT NOT NULL UNIQUE,
    issued       TIMESTAMPTZ NOT NULL,
    redeemed     TIMESTAMPTZ DEFAULT NULL,
    created      TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_coupon_cpid ON coupon (cpid);
CREATE INDEX idx_coupon_code ON coupon (code);
CREATE INDEX idx_coupon_issued ON coupon (issued);
CREATE INDEX idx_coupon_redeemed ON coupon (redeemed);
CREATE INDEX idx_coupon_created ON coupon (created);
CREATE INDEX idx_coupon_pid ON coupon (pid);

CREATE TABLE plan_purchase (
    id           SERIAL PRIMARY KEY,
    uid          INTEGER NOT NULL REFERENCES "user"(uid) ON DELETE CASCADE,
    prid         INTEGER REFERENCES pricing(prid) ON DELETE SET NULL,
    cpid         INTEGER REFERENCES coupon(cpid) ON DELETE SET NULL,
    amount       NUMERIC(10, 2) NOT NULL,
    credits      INTEGER NOT NULL,
    transid      TEXT NOT NULL UNIQUE,
    checkout_payload JSONB,
    created      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_poster_embedding_ivfflat ON poster
USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);

-- Permissions and per-user settings. Poster-wide configuration is stored in poster.attributes.

CREATE TABLE userposter (
    uid       INTEGER NOT NULL REFERENCES "user"(uid) ON DELETE CASCADE,
    pid       INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    editor     INTEGER NOT NULL CHECK (editor IN (0, 1)),
    settings  JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (uid, pid)
);

CREATE INDEX idx_userposter_uid ON userposter (uid);
CREATE INDEX idx_userposter_pid ON userposter (pid);

CREATE FUNCTION poster_access(owner_id INTEGER, poster_id INTEGER, user_id INTEGER,
                              needs_edit BOOLEAN DEFAULT FALSE)
RETURNS BOOLEAN LANGUAGE SQL STABLE AS $$
    SELECT owner_id = user_id OR EXISTS (
        SELECT 1 FROM userposter u WHERE u.pid = poster_id AND u.uid = user_id
        AND (NOT needs_edit OR u.editor = 1)
    )
$$;

CREATE TABLE sharing (
    pid       INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    email     TEXT NOT NULL,
    message   TEXT,
    editor    INTEGER NOT NULL DEFAULT 0 CHECK (editor IN (0, 1)),
    created   TIMESTAMPTZ NOT NULL,
    expires   TIMESTAMPTZ,
    updated   TIMESTAMPTZ,
    UNIQUE (pid, email)
);

CREATE INDEX idx_sharing_email ON sharing (email);
CREATE INDEX idx_sharing_created ON sharing (created);
CREATE INDEX idx_sharing_expires ON sharing (expires);
CREATE INDEX idx_sharing_updated ON sharing (updated);

-- records the purchase of a poster so that it can be downloaded

CREATE TABLE purchase (
    pid       INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    uid       INTEGER NOT NULL REFERENCES "user"(uid) ON DELETE CASCADE,
    amount    NUMERIC(10, 2) NOT NULL,
    transid   TEXT NOT NULL,
    created   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (pid, uid)
);

CREATE INDEX idx_purchase_uid ON purchase (uid);

CREATE TABLE download (
    did       SERIAL PRIMARY KEY,
    pid       INTEGER REFERENCES poster(pid) ON DELETE CASCADE,
    uid       INTEGER NOT NULL REFERENCES "user"(uid) ON DELETE CASCADE, 
    hash      TEXT NOT NULL,
    created   TIMESTAMPTZ NOT NULL,
    next_download_at TIMESTAMPTZ
);

CREATE INDEX idx_download_pid ON download (pid);
CREATE INDEX idx_download_uid ON download (uid);

CREATE TABLE show (
    cid         INTEGER NOT NULL REFERENCES conference(cid) ON DELETE CASCADE,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    searchable  INTEGER NOT NULL CHECK (searchable IN (0, 1)),
    approved    TIMESTAMPTZ,
    UNIQUE (cid, pid)
);

CREATE INDEX idx_show_pid ON show (pid);
CREATE INDEX idx_show_approved ON show (approved) WHERE approved IS NULL;

CREATE TABLE source (
    sid         SERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN (
        'text', 'svg', 'mixed', 'image', 'math', 'math expression', 'chart', 'table',
        'diagram', 'logo', 'moreinfo', 'qrcode', 'thumbnail'
    )),
    parent      INTEGER REFERENCES source(sid) ON DELETE CASCADE,
    text        TEXT,
    description TEXT,
    extracted   BOOLEAN NOT NULL DEFAULT TRUE,
    size        INTEGER NOT NULL,
    height      INTEGER,
    width       INTEGER,
    dpi         DOUBLE PRECISION CHECK (dpi > 0 AND dpi < 'Infinity'::double precision),
    complexity  REAL,
    legibility  REAL, -- fraction of detected features visible at default viewing conditions
    fileid      UUID,
    storage_uri TEXT, -- absolute local path or gs://bucket/key for an original upload
    hash        TEXT, -- prevents repeatedly extracted the same item
    filename    TEXT, -- original filename of the uploaded file without the path
    mimetype    TEXT NOT NULL,
    added       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    usable      BOOLEAN NOT NULL DEFAULT TRUE,
    search_vector tsvector,
    embedding   vector(1536)
);

CREATE INDEX idx_source_pid ON source (pid);
CREATE INDEX idx_source_fileid ON source (fileid);
CREATE INDEX idx_source_parent ON source (parent);
CREATE INDEX idx_source_pid_hash_sid ON source (pid, hash, sid)
WHERE kind <> 'thumbnail';
CREATE INDEX idx_source_pid_added_sid ON source (pid, added, sid)
WHERE kind <> 'thumbnail';

-- Allow at most one source of each special kind per poster.
CREATE UNIQUE INDEX idx_source_pid_kind_unique ON source (pid, kind)
WHERE kind IN ('logo', 'moreinfo', 'qrcode', 'thumbnail');

CREATE INDEX idx_source_embedding_ivfflat ON source
USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);

CREATE TYPE section_which AS ENUM(
    'title', 'abstract', 'introduction', 'materials and methods', 'results',
    'conclusion', 'qrcode', 'literature cited', 'additional information',
    'acknowledgements'
);

CREATE TABLE assessment (
    aid         SERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    cid         INTEGER REFERENCES conference(cid) ON DELETE CASCADE,
    sid         INTEGER REFERENCES source(sid) ON DELETE CASCADE,
    section     section_which NOT NULL,
    rating      TEXT NOT NULL CHECK (rating IN ('none', 'weakly', 'somewhat', 'significantly', 'highly', 'definitively')),
    explanation TEXT NOT NULL,
    criteria               JSONB,
    supported_elements     TEXT[],
    limitations            TEXT[],
    suggested_improvements TEXT[],
    created     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_assessment_pid ON assessment (pid);
CREATE INDEX idx_assessment_cid ON assessment (cid);
CREATE UNIQUE INDEX idx_assessment_sid_section ON assessment (sid, section);

CREATE TABLE authors (
    aid         SERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    affiliation TEXT,
    email       TEXT,
    errata      TEXT,
    UNIQUE (pid, name)
);

CREATE INDEX idx_authors_pid ON authors (pid);

CREATE TABLE section (
    xid         SERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    which       section_which NOT NULL,
    alias       TEXT,
    content     TEXT NOT NULL,
    original    TEXT,
    updated     TIMESTAMPTZ NOT NULL,
    search_vector tsvector,
    embedding   vector(1536),
    UNIQUE (pid, which)
);

CREATE UNIQUE INDEX idx_section_pid_which ON section (pid, which);

CREATE TABLE summarization (
    zid         SERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    which       section_which NOT NULL,
    words       INTEGER NOT NULL,
    summary     TEXT NOT NULL,
    source_hash TEXT NOT NULL DEFAULT '', -- summaries of older section content are not reused
    created     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX idx_summarization_pid_which_words ON summarization (pid, which, words);

CREATE TABLE fitting_runs (
    run_id      UUID PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    uid         INTEGER NOT NULL,
    cancelled   BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_fitting_runs_pid ON fitting_runs (pid);

CREATE TABLE sizings (
    sizing_id   BIGSERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    section     section_which NOT NULL,
    length      INTEGER NOT NULL CHECK (length > 0),
    text        TEXT NOT NULL,
    source_text TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    run_id      UUID REFERENCES fitting_runs(run_id) ON DELETE CASCADE,
    expected_text TEXT,
    version     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_sizings_pid_section ON sizings (pid, section, length, version);
CREATE INDEX idx_sizings_source_hash ON sizings (source_hash);
CREATE INDEX idx_sizings_run_id ON sizings (run_id);
CREATE INDEX idx_sizings_pid_version ON sizings (pid, version DESC);

CREATE TABLE fitting_applications (
    application_id BIGSERIAL PRIMARY KEY,
    run_id      UUID NOT NULL REFERENCES fitting_runs(run_id) ON DELETE CASCADE,
    sizing_id   BIGINT NOT NULL REFERENCES sizings(sizing_id) ON DELETE CASCADE,
    section     section_which NOT NULL,
    prior_text  TEXT NOT NULL,
    applied_text TEXT NOT NULL,
    rolled_back BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_fitting_applications_run_id_application_id
ON fitting_applications (run_id, application_id DESC);
CREATE INDEX idx_fitting_applications_sizing_id ON fitting_applications (sizing_id);

CREATE TABLE keyterm (
    cid         INTEGER REFERENCES conference(cid) ON DELETE CASCADE,
    pid         INTEGER REFERENCES poster(pid) ON DELETE CASCADE,
    text        TEXT NOT NULL,
    UNIQUE (cid, text),
    CHECK (cid IS NOT NULL OR pid IS NOT NULL)
);

CREATE INDEX idx_keyterm_pid ON keyterm (pid);

CREATE TABLE attachment (
    tid         SERIAL PRIMARY KEY,
    pid         INTEGER NOT NULL REFERENCES poster(pid) ON DELETE CASCADE,
    name        TEXT,
    description TEXT,
    filename    TEXT NOT NULL,
    mimetype    TEXT NOT NULL,
    created     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_attachment_pid ON attachment (pid);

CREATE TABLE generator (
    gid         SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT,
    created     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_generator_name ON generator (name);

CREATE TABLE generated (
    gid         INTEGER NOT NULL REFERENCES generator(gid) ON DELETE CASCADE,
    sid         INTEGER NOT NULL REFERENCES source(sid) ON DELETE CASCADE,
    grade       INT NOT NULL CHECK (grade >= 1 AND grade <= 6), -- bad, poor, fair, good, very good, excellent
    created     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (gid, sid)
);

CREATE INDEX idx_generated_gid ON generated (gid);
CREATE INDEX idx_generated_sid ON generated (sid);

CREATE TABLE feedback (
    fid         SERIAL PRIMARY KEY,
    cid         INTEGER REFERENCES conference(cid) ON DELETE CASCADE,
    pid         INTEGER REFERENCES poster(pid) ON DELETE CASCADE,
    feedback    TEXT NOT NULL,
    created     TIMESTAMPTZ NOT NULL,
    reviewed    TIMESTAMPTZ,
    CHECK (cid IS NOT NULL OR pid IS NOT NULL)
);

CREATE INDEX idx_feedback_cid ON feedback (cid);
CREATE INDEX idx_feedback_pid ON feedback (pid);
CREATE INDEX idx_feedback_reviewed ON feedback (reviewed) WHERE reviewed IS NULL;

-- Seed administration record (password: Fr33d0m)
INSERT INTO administration (username, password, updated)
SELECT 'root', '$2b$12$Pe3/OcSm/3Jy.iuU0qbUaO2NbS1q6xbgAfaLiNpYXW2va2Ev7pZTC', NOW()
WHERE NOT EXISTS (SELECT 1 FROM administration WHERE username = 'root');

-- =========================================================================
-- Full-text search
-- =========================================================================

CREATE FUNCTION trg_section_original()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        NEW.original := OLD.original;
    ELSE
        NEW.original := NULL;
    END IF;
    IF NEW.original IS NULL AND NEW.content ~ '[^[:space:]]' THEN
        NEW.original := NEW.content;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER section_original
BEFORE INSERT OR UPDATE ON section
FOR EACH ROW EXECUTE FUNCTION trg_section_original();

-- Source and section vectors use NEW values so inserts and edits are indexed
-- before the row is visible to queries.
CREATE FUNCTION trg_source_fts()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('english', coalesce(NEW.text, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(NEW.description, '')), 'B');
    RETURN NEW;
END;
$$;

CREATE FUNCTION trg_section_fts()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector := to_tsvector('english', coalesce(NEW.content, ''));
    RETURN NEW;
END;
$$;

CREATE TRIGGER source_fts_update
BEFORE INSERT OR UPDATE OF text, description
ON source
FOR EACH ROW EXECUTE FUNCTION trg_source_fts();

CREATE TRIGGER section_fts_update
BEFORE INSERT OR UPDATE OF content
ON section
FOR EACH ROW EXECUTE FUNCTION trg_section_fts();

CREATE INDEX idx_source_fts ON source USING GIN (search_vector);
CREATE INDEX idx_section_fts ON section USING GIN (search_vector);

-- ── Conference ────────────────────────────────────────────────────────────

CREATE INDEX idx_conference_fts ON conference USING GIN (search_vector);

-- Recompute the tsvector for a single conference.
-- Weights: name=A, location=B, description=C, keyterms=A
CREATE FUNCTION conference_search_vector(cid_in INTEGER)
RETURNS tsvector LANGUAGE sql STABLE AS $$
    SELECT
        setweight(to_tsvector('english', coalesce(c.name,        '')), 'A') ||
        setweight(to_tsvector('english', coalesce(c.location,    '')), 'B') ||
        setweight(to_tsvector('english', coalesce(c.description, '')), 'C') ||
        setweight(to_tsvector('english', coalesce(
            (SELECT string_agg(text, ' ') FROM keyterm WHERE cid = cid_in), ''
        )), 'A')
    FROM conference c
    WHERE c.cid = cid_in;
$$;

-- Fired before insert/update of text columns; keeps search_vector current.
-- Uses NEW so inserted rows are indexed before they are visible to queries.
CREATE FUNCTION trg_conference_fts()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('english', coalesce(NEW.name,        '')), 'A') ||
        setweight(to_tsvector('english', coalesce(NEW.location,    '')), 'B') ||
        setweight(to_tsvector('english', coalesce(NEW.description, '')), 'C') ||
        setweight(to_tsvector('english', coalesce(
            (SELECT string_agg(text, ' ') FROM keyterm WHERE cid = NEW.cid), ''
        )), 'A');
    RETURN NEW;
END;
$$;

CREATE TRIGGER conference_fts_update
BEFORE INSERT OR UPDATE OF name, description, location
ON conference
FOR EACH ROW EXECUTE FUNCTION trg_conference_fts();

-- ── Poster ────────────────────────────────────────────────────────────────

CREATE INDEX idx_poster_fts ON poster USING GIN (search_vector);

CREATE FUNCTION poster_search_vector(pid_in INTEGER)
RETURNS tsvector LANGUAGE sql STABLE AS $$
    SELECT
        setweight(to_tsvector('english', coalesce(p.description, '')), 'B') ||
        setweight(to_tsvector('english', coalesce(
            (SELECT content FROM section WHERE pid = pid_in AND which = 'title'), ''
        )), 'A') ||
        setweight(to_tsvector('english', coalesce(
            (SELECT string_agg(content, ' ' ORDER BY which)
             FROM section WHERE pid = pid_in AND which != 'title'), ''
        )), 'D') ||
        setweight(to_tsvector('english', coalesce(
            (SELECT string_agg(name || ' ' || coalesce(affiliation, ''), ' ' ORDER BY aid)
             FROM authors WHERE pid = pid_in), ''
        )), 'B') ||
        setweight(to_tsvector('english', coalesce(
            (SELECT string_agg(text, ' ') FROM keyterm WHERE pid = pid_in), ''
        )), 'A')
    FROM poster p WHERE p.pid = pid_in;
$$;

CREATE FUNCTION trg_poster_fts()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        UPDATE poster SET search_vector = poster_search_vector(NEW.pid)
        WHERE pid = NEW.pid;
        RETURN NEW;
    END IF;
    NEW.search_vector := setweight(to_tsvector('english', coalesce(NEW.description, '')), 'B');
    RETURN NEW;
END;
$$;

CREATE FUNCTION trg_poster_child_fts()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP != 'INSERT' THEN
        UPDATE poster SET search_vector = poster_search_vector(OLD.pid)
        WHERE pid = OLD.pid;
    END IF;
    IF TG_OP != 'DELETE' THEN
        UPDATE poster SET search_vector = poster_search_vector(NEW.pid)
        WHERE pid = NEW.pid;
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER poster_fts_insert BEFORE INSERT ON poster
FOR EACH ROW EXECUTE FUNCTION trg_poster_fts();
CREATE TRIGGER poster_fts_update AFTER UPDATE OF description ON poster
FOR EACH ROW EXECUTE FUNCTION trg_poster_fts();
CREATE TRIGGER section_poster_fts AFTER INSERT OR UPDATE OR DELETE ON section
FOR EACH ROW EXECUTE FUNCTION trg_poster_child_fts();
CREATE TRIGGER authors_poster_fts AFTER INSERT OR UPDATE OR DELETE ON authors
FOR EACH ROW EXECUTE FUNCTION trg_poster_child_fts();
CREATE TRIGGER keyterm_poster_fts AFTER INSERT OR UPDATE OR DELETE ON keyterm
FOR EACH ROW EXECUTE FUNCTION trg_poster_child_fts();

-- New rows and edited text are indexed by the triggers above.