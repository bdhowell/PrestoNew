-- The /content/review page was removed; resume those posters at the preceding step.
UPDATE poster
SET resumption = regexp_replace(resumption, '^(https?://[^/]+)?/content/review(?=[?#]|$)', '\1/content/evaluate')
WHERE resumption ~ '^(https?://[^/]+)?/content/review([?#]|$)';
