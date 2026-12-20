"""Bounded offline review of retained live samples. No service or queue changes."""
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import time

from app.decoder_context import build_decoder_contexts, installed_contexts
from app.decoder_registry import DecoderRegistry
from app.decoder_pipeline import DecoderPipeline
from app.gr_satellites_decoder import register_gr_satellites_decoder
from app.special_decoders import register_special
from app.iq_doppler_track import load_recording_orbit
from app.iq_storage import IQStorage
from app.satellite_tracker import SatelliteTracker


def main():
    config=Path("/opt/ground-station/config/station.json")
    settings=json.loads(config.read_text())
    paths=settings["storage"]
    cache=Path(paths.get("satellites_dir") or paths.get("satellites") or "/var/lib/ground-station/satellites")
    tracker=SatelliteTracker(config_path=str(config),cache_dir=str(cache))
    storage=IQStorage(base_dir=paths["raw_dir"])
    registry=DecoderRegistry()
    register_special(registry,tracker.get_doppler,
                     audio_review_enabled=settings.get("sdr", {}).get("audio_review_enabled") is True)
    register_gr_satellites_decoder(registry,doppler_at=tracker.get_doppler,timeout_seconds=90)
    db=sqlite3.connect("file:/var/lib/ground-station/database/groundstation.db?mode=ro",uri=True,timeout=10)
    rows=db.execute("""SELECT s.id,s.iq_file_path,s.capture_session_key, s.metadata
        FROM capture_segments s JOIN capture_sessions c ON s.capture_session_key=c.session_key
        WHERE s.status='completed' AND s.iq_file_path IS NOT NULL AND
        json_extract(c.metadata,'$.capture_mode')='live' AND
        datetime(s.started_at)>datetime('now','-24 hours') AND
        NOT EXISTS(SELECT 1 FROM decode_jobs j WHERE j.capture_segment_id=s.id AND
           (j.status IN ('pending','processing','decoded') OR j.next_retry_at IS NOT NULL))
        ORDER BY s.id DESC LIMIT 200""").fetchall()
    db.close()
    done=set()
    deadline=time.monotonic()+240
    for segment,path,session,meta in rows:
        if len(done)>=4 or time.monotonic()>deadline:
            break
        if not Path(path).is_file():
            continue
        try:
            side=json.loads(Path(path).with_suffix(".json").read_text())
            contexts=build_decoder_contexts(side) or build_decoder_contexts(json.loads(meta))
            for ctx in installed_contexts(contexts,registry):
                protocol=ctx["protocol"]
                if protocol not in ("AX25","LORA","AUDIO","SSTV") or protocol in done:
                    continue
                started=datetime.fromisoformat(side["started_at"])
                n=ctx["norad_id"]
                sats=[]
                for csv in cache.glob("*.csv"):
                    try:
                        sat,epoch=load_recording_orbit(csv,n,started,tracker.timescale)
                        sats.append((abs((epoch-started).total_seconds()),sat))
                    except (ValueError,OSError):
                        continue
                if not sats or min(s[0] for s in sats)>3*86400:
                    continue
                tracker.satellites[n]=min(sats,key=lambda s:s[0])[1]
                ctx.update(capture_segment_id=segment,capture_session_key=session)
                done.add(protocol)
                saved=[]
                pipeline=DecoderPipeline(registry,message_saver=saved.append,iq_storage=storage)
                print("Replay",segment,n,protocol,flush=True)
                result=pipeline.process_recording(path,ctx)
                print("Sonuç",result["status"],result.get("error",""),flush=True)
                for message in saved:
                    if message.get("decode_status")=="decoded":
                        outfile=Path.home()/f"gs-replay-{segment}-{protocol}.json"
                        outfile.write_text(json.dumps(saved,default=str))
                        outfile.chmod(0o600)
                        print("İnceleme dosyası",outfile,flush=True)
                        break
                break
        except Exception as exc:
            print("IQ",segment,exc,flush=True)
    if not done:
        print("Uygun geçmiş IQ ve yörünge eşleşmesi yok.")


if __name__=="__main__":
    main()
