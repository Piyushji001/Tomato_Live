-- The v1 signature that verified when an event was first processed.
-- Lets us tell a byte-identical replay of a captured request (same signature -> 409)
-- apart from a provider re-delivery that was re-signed with a fresh timestamp (-> 200 duplicate).
ALTER TABLE webhook_events ADD COLUMN signature TEXT;
