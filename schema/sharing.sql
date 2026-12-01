DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'sharing'
          AND column_name = 'sent'
    ) THEN
        ALTER TABLE sharing RENAME COLUMN sent TO created;
    END IF;
END
$$;

ALTER TABLE sharing ADD COLUMN IF NOT EXISTS message TEXT;
ALTER TABLE sharing ADD COLUMN IF NOT EXISTS editor INTEGER NOT NULL DEFAULT 0
    CHECK (editor IN (0, 1));
ALTER INDEX IF EXISTS idx_sharing_sent RENAME TO idx_sharing_created;

CREATE OR REPLACE FUNCTION poster_access(
    owner_id INTEGER, poster_id INTEGER, user_id INTEGER, needs_edit BOOLEAN DEFAULT FALSE
) RETURNS BOOLEAN LANGUAGE SQL STABLE AS $$
    SELECT owner_id = user_id OR EXISTS (
        SELECT 1 FROM userposter u WHERE u.pid = poster_id AND u.uid = user_id
        AND (NOT needs_edit OR u.editor = 1)
    )
$$;
