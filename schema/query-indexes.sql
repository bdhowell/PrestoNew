-- Run without --single-transaction so existing tables remain writable.
-- KVStore creates owner-column indexes when runtime memory tables initialize.

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_poster_cid ON poster (cid);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_purchase_uid ON purchase (uid);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_download_uid ON download (uid);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fitting_runs_pid ON fitting_runs (pid);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sizings_pid_section
    ON sizings (pid, section, length, version);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sizings_run_id ON sizings (run_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fitting_applications_run_id_application_id
    ON fitting_applications (run_id, application_id DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fitting_applications_sizing_id
    ON fitting_applications (sizing_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_user_lower_email ON "user" (lower(email));
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_user_lower_username ON "user" (lower(username));
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_source_pid_hash_sid
    ON source (pid, hash, sid) WHERE kind <> 'thumbnail';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_source_pid_added_sid
    ON source (pid, added, sid) WHERE kind <> 'thumbnail';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sizings_pid_version ON sizings (pid, version DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sizings_source_hash ON sizings (source_hash);
