CREATE OR REPLACE FUNCTION pg_temp.normalize_graphic_placements(value TEXT)
RETURNS TEXT LANGUAGE plpgsql STRICT AS $$
DECLARE
    tag TEXT[];
    original TEXT;
    normalized TEXT;
    old_placement TEXT;
    new_placement TEXT;
BEGIN
    FOR tag IN SELECT regexp_matches(value, '<span[[:space:]][^>]*>', 'gi') LOOP
        original := tag[1];
        IF original !~* '[[:space:]]class[[:space:]]*=[[:space:]]*(["'']([^"'']*[[:space:]])?graphic([[:space:]][^"'']*)?["'']|graphic([[:space:]>]))' THEN
            CONTINUE;
        END IF;
        normalized := original;
        FOR old_placement, new_placement IN
            SELECT * FROM (VALUES
                ('free', 'center'),
                ('top-left', 'left'), ('left-middle', 'left'), ('bottom-left', 'left'),
                ('top-center', 'center'), ('bottom-center', 'center'),
                ('top-right', 'right'), ('right-middle', 'right'), ('bottom-right', 'right')
            ) AS placements(old_value, new_value)
        LOOP
            normalized := regexp_replace(
                normalized,
                '([[:space:]]data-placement[[:space:]]*=[[:space:]]*)(["''])' || old_placement || '\2',
                '\1\2' || new_placement || '\2', 'gi'
            );
            normalized := regexp_replace(
                normalized,
                '([[:space:]]data-placement[[:space:]]*=[[:space:]]*)' || old_placement || '([[:space:]>])',
                '\1' || new_placement || '\2', 'gi'
            );
        END LOOP;
        value := replace(value, original, normalized);
    END LOOP;
    RETURN value;
END
$$;

UPDATE section
SET content = pg_temp.normalize_graphic_placements(content)
WHERE content IS DISTINCT FROM pg_temp.normalize_graphic_placements(content);

UPDATE sizings
SET text = pg_temp.normalize_graphic_placements(text),
    expected_text = pg_temp.normalize_graphic_placements(expected_text),
    source_hash = CASE
        WHEN source_text IS DISTINCT FROM pg_temp.normalize_graphic_placements(source_text)
        THEN encode(sha256(convert_to(pg_temp.normalize_graphic_placements(source_text), 'UTF8')), 'hex')
        ELSE source_hash
    END,
    source_text = pg_temp.normalize_graphic_placements(source_text)
WHERE text IS DISTINCT FROM pg_temp.normalize_graphic_placements(text)
   OR expected_text IS DISTINCT FROM pg_temp.normalize_graphic_placements(expected_text)
   OR source_text IS DISTINCT FROM pg_temp.normalize_graphic_placements(source_text);

UPDATE fitting_applications
SET prior_text = pg_temp.normalize_graphic_placements(prior_text),
    applied_text = pg_temp.normalize_graphic_placements(applied_text)
WHERE prior_text IS DISTINCT FROM pg_temp.normalize_graphic_placements(prior_text)
   OR applied_text IS DISTINCT FROM pg_temp.normalize_graphic_placements(applied_text);
