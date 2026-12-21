import sqlite3, unittest
from app.observations import migrate, index_message, public_readings


class Observations(unittest.TestCase):
    def test_migration(self):
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY,norad_id,captured_at,metadata)")
        db.execute("INSERT INTO messages VALUES(1,1,'legacy','bad json')")
        migrate(db)
        migrate(db)
        self.assertEqual(list(db.execute("SELECT * FROM scientific_measurements")),[])
        self.assertTrue(db.execute("SELECT count(*) FROM science_catalog").fetchone()[0])
        index_message(db,1,dict(decode_status="decoded",metadata={"content_text":{"public":True}}))
        self.assertEqual(db.execute("SELECT captured_at FROM meaningful_messages").fetchone()[0],"legacy")

    def test_no_fake_measurements(self):
        for value in (float("nan"),True,"123"):
            self.assertFalse(public_readings({"science_measurements":{"measurements":[
                dict(category="radiation",name="counts",decoded_value=value)]}}))
