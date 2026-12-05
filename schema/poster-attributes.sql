ALTER TABLE poster ADD COLUMN IF NOT EXISTS attributes JSONB;

UPDATE poster SET attributes = '{}'::jsonb WHERE attributes IS NULL;

ALTER TABLE poster
    ALTER COLUMN attributes SET DEFAULT
        '{"listSpacing": 1.5, "sentenceSeparation": 1.5, "lineSpacing": 1.5, "sideMargins": 1.0}'::jsonb,
    ALTER COLUMN attributes SET NOT NULL;

UPDATE poster p
SET attributes = jsonb_strip_nulls(jsonb_build_object(
        'layout-resizing', up.settings->'layout-resizing',
        'font-sizing', up.settings->'font-sizing',
        'layout-geometry', up.settings->'layout-geometry',
        'theme-settings', up.settings->'theme-settings'
    ))
    || coalesce(p.attributes, '{}'::jsonb)
FROM userposter up
WHERE up.pid = p.pid AND up.uid = p.uid
  AND (up.settings ?| ARRAY[
      'layout-resizing', 'font-sizing', 'layout-geometry', 'theme-settings'
  ]::text[]);

UPDATE userposter
SET settings = settings - ARRAY[
    'layout-resizing', 'font-sizing', 'layout-geometry', 'theme-settings'
]::text[]
WHERE settings ?| ARRAY[
    'layout-resizing', 'font-sizing', 'layout-geometry', 'theme-settings'
]::text[];

UPDATE poster
SET attributes = jsonb_build_object(
    'listSpacing', 1.5,
    'sentenceSeparation', 1.5,
    'lineSpacing', 1.5,
    'sideMargins', 1.0
) || attributes;
