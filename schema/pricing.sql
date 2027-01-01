ALTER TABLE "user" ADD COLUMN printable INTEGER NOT NULL DEFAULT 0 CHECK (printable >= 0);

CREATE TYPE extent AS ENUM ('or more', 'exactly', 'or fewer');
CREATE TYPE eligibility AS ENUM ('student', 'academic', 'professional', 'general');

CREATE TABLE pricing (
    prid SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    eligibility ELIGIBILITY NOT NULL,
    downloads SMALLINT NOT NULL CHECK (downloads BETWEEN 0 AND 500),
    posters SMALLINT NOT NULL CHECK (posters > 0),
    extent EXTENT NOT NULL,
    price NUMERIC(10,2) NOT NULL CHECK (price >= 0),
    referred NUMERIC(10,2) NOT NULL CHECK (referred >= 0),
    referrals SMALLINT NOT NULL CHECK (referrals >= -1),
    scope TEXT NOT NULL CHECK (scope IN ('global', 'conference')),
    cid INTEGER REFERENCES conference(cid) ON DELETE CASCADE,
    begins TIMESTAMPTZ NOT NULL,
    ends TIMESTAMPTZ,
    extended TIMESTAMPTZ,
    successor INTEGER REFERENCES pricing(prid) ON DELETE SET NULL,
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
    camid SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    discount NUMERIC(10,2) NOT NULL,
    pricepctg BOOLEAN NOT NULL,
    usage_limit INTEGER DEFAULT NULL,
    used INTEGER DEFAULT 0,
    begins TIMESTAMPTZ NOT NULL,
    ends TIMESTAMPTZ,
    created TIMESTAMPTZ NOT NULL,
    updated TIMESTAMPTZ
);
CREATE INDEX idx_campaign_camid ON campaign (camid);
CREATE INDEX idx_campaign_begins ON campaign (begins);
CREATE INDEX idx_campaign_ends ON campaign (ends);
CREATE INDEX idx_campaign_created ON campaign (created);
CREATE INDEX idx_campaign_updated ON campaign (updated);
CREATE INDEX idx_campaign_usage_limit ON campaign (usage_limit);

CREATE TABLE coupon (
    cpid SERIAL PRIMARY KEY,
    camid INTEGER REFERENCES campaign(camid) ON DELETE CASCADE,
    pid INTEGER REFERENCES poster(pid) ON DELETE CASCADE,
    code TEXT NOT NULL UNIQUE,
    issued TIMESTAMPTZ NOT NULL,
    redeemed TIMESTAMPTZ DEFAULT NULL,
    created TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_coupon_cpid ON coupon (cpid);
CREATE INDEX idx_coupon_code ON coupon (code);
CREATE INDEX idx_coupon_issued ON coupon (issued);
CREATE INDEX idx_coupon_redeemed ON coupon (redeemed);
CREATE INDEX idx_coupon_created ON coupon (created);
CREATE INDEX idx_coupon_pid ON coupon (pid);

CREATE TABLE plan_purchase (
    id SERIAL PRIMARY KEY,
    uid INTEGER NOT NULL REFERENCES "user"(uid) ON DELETE CASCADE,
    prid INTEGER REFERENCES pricing(prid) ON DELETE SET NULL,
    cpid INTEGER REFERENCES coupon(cpid) ON DELETE SET NULL,
    amount NUMERIC(10,2) NOT NULL,
    credits INTEGER NOT NULL,
    transid TEXT NOT NULL UNIQUE,
    created TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
