"""Database-level protection for the ledger: rows are immutable, and every journal
transaction must balance (debits = credits) by the time its database transaction commits."""

from django.db import migrations

IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION coins_forbid_modification() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% on % is not allowed: ledger rows are immutable', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;
"""

BALANCED_FN = """
CREATE OR REPLACE FUNCTION coins_check_journal_balanced() RETURNS trigger AS $$
DECLARE
    total_debit bigint;
    total_credit bigint;
    entry_count integer;
BEGIN
    SELECT COALESCE(SUM(amount) FILTER (WHERE direction = 'debit'), 0),
           COALESCE(SUM(amount) FILTER (WHERE direction = 'credit'), 0),
           COUNT(*)
      INTO total_debit, total_credit, entry_count
      FROM coins_ledgerentry
     WHERE transaction_id = NEW.transaction_id;
    IF total_debit <> total_credit OR entry_count < 2 THEN
        RAISE EXCEPTION 'journal transaction % is unbalanced (debits %, credits %, entries %)',
            NEW.transaction_id, total_debit, total_credit, entry_count
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""

FORWARD = [
    IMMUTABLE_FN,
    BALANCED_FN,
    """CREATE TRIGGER coins_journaltransaction_immutable
       BEFORE UPDATE OR DELETE ON coins_journaltransaction
       FOR EACH ROW EXECUTE FUNCTION coins_forbid_modification();""",
    """CREATE TRIGGER coins_ledgerentry_immutable
       BEFORE UPDATE OR DELETE ON coins_ledgerentry
       FOR EACH ROW EXECUTE FUNCTION coins_forbid_modification();""",
    """CREATE CONSTRAINT TRIGGER coins_ledgerentry_balanced
       AFTER INSERT ON coins_ledgerentry
       DEFERRABLE INITIALLY DEFERRED
       FOR EACH ROW EXECUTE FUNCTION coins_check_journal_balanced();""",
]

REVERSE = [
    "DROP TRIGGER IF EXISTS coins_ledgerentry_balanced ON coins_ledgerentry;",
    "DROP TRIGGER IF EXISTS coins_ledgerentry_immutable ON coins_ledgerentry;",
    "DROP TRIGGER IF EXISTS coins_journaltransaction_immutable ON coins_journaltransaction;",
    "DROP FUNCTION IF EXISTS coins_check_journal_balanced();",
    "DROP FUNCTION IF EXISTS coins_forbid_modification();",
]


class Migration(migrations.Migration):
    dependencies = [("coins", "0002_initial")]
    operations = [migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE)]
