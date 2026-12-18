CREATE TABLE ref_fault (
    id integer PRIMARY KEY,
    query_delay_ms integer NOT NULL DEFAULT 0
);

INSERT INTO ref_fault (id, query_delay_ms) VALUES (1, 0);

-- Application traffic uses a non-superuser so connection limits apply to it.
-- The runner keeps the superuser role `ref` for setup and cleanup.
CREATE USER refapp WITH PASSWORD 'refapp' NOSUPERUSER NOCREATEDB NOCREATEROLE LOGIN;
GRANT CONNECT ON DATABASE ref TO refapp;
GRANT USAGE ON SCHEMA public TO refapp;
GRANT SELECT ON TABLE ref_fault TO refapp;
