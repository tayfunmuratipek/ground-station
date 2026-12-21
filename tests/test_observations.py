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

    def test_existing_measurement_and_private_frame(self):
        import json
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY,norad_id,captured_at,metadata,protocol,decode_status)")
        report={"science_measurements":{"measurements":[dict(category="radiation",name="counts",decoded_value=1)]}}
        for i in [1,2]:
            if i==2:
                report["crc_valid"]=False
            db.execute("INSERT INTO messages VALUES(?,1,'t',?,'AX25','decoded')",(i,json.dumps(report)))
        migrate(db)
        migrate(db)
        self.assertEqual(list(db.execute("SELECT content_class FROM observation_index ORDER BY message_id")),
                         [("Scientific Measurement",),("Frame Decoded",)])
