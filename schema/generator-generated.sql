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
    grade       INT NOT NULL CHECK (grade >= 1 AND grade <= 6),
    created     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (gid, sid)
);

CREATE INDEX idx_generated_gid ON generated (gid);
CREATE INDEX idx_generated_sid ON generated (sid);
