ALTER TABLE section ADD COLUMN IF NOT EXISTS original TEXT;

UPDATE section SET original = content
WHERE original IS NULL AND content ~ '[^[:space:]]';

CREATE OR REPLACE FUNCTION trg_section_original()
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

DROP TRIGGER IF EXISTS section_original ON section;
CREATE TRIGGER section_original
BEFORE INSERT OR UPDATE ON section
FOR EACH ROW EXECUTE FUNCTION trg_section_original();
