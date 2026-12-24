"""Local interpretation and explicit public eligibility for human content."""
import hashlib
import re
import unicodedata


def readable(data):
    if not isinstance(data, bytes) or len(data)>512:
        return None
    try:
        text=unicodedata.normalize("NFC",data.rstrip(b"\0 ").decode("utf8"))
    except UnicodeError:
        return None
    if not text or not all(c.isprintable() or c in "\t\n\r" for c in text):
        return None
    return text


def interpret(message):
    meta=message["metadata"]
    app=meta.get("application_telemetry") or {}
    ax=meta.get("protocol_analysis") or {}
    if message.get("decode_status")!="decoded" or not isinstance(app,dict) or not isinstance(ax,dict):
        return
    if not app and not ax:
        return
    from app.message_verification import classify
    if classify(message)["publication_status"] in (
        "technical_only", "unverified_eligible", "raw_transport_eligible", "morse_eligible", "audio_eligible"
    ):
        return
    kind, public, text="text",False,app.get("decoded_text")
    if (message.get("norad_id")==39444 and app.get("decoder")=="funcube_1"
            and re.fullmatch(r"FM\d+",str(app.get("packet_type")))):
        kind,public="fitter",True
    elif (message.get("norad_id")==55012 and app.get("packet_type")=="CONNECTA-TEXT"
          and ax.get("structure_valid") and app.get("decoder")=="connecta_t1_2"):
        kind,public="beacon",True
    elif ax.get("structure_valid"):
        text=ax.get("decoded_text")
        if isinstance(text,str) and re.match(r"^:.{9}:",text):
            kind="aprs_direct"
        elif isinstance(text,str) and text.startswith(">"):
            kind="aprs_status"
            public=meta.get("crc_valid") is True
        elif str(ax.get("destination","")).split("-")[0] in ("MAIL","PACSAT","BBS"):
            kind="store_forward"
    if not isinstance(text,str) or not 4<=len(text)<=512 or not readable(text.encode("utf8","replace")):
        return
    if not any(c.isalpha() for c in text):
        return
    if re.match(r"^:.{9}:",text) or re.search(r"@|https?://|\d{7,}",text):
        public=False
    digest=hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()
    meta["content_text"]=dict(kind=kind,text=text,public=bool(public),digest=digest)


def voice_candidate(samples):
    """Conservative speech-band activity screen, not proof of intelligibility."""
    import numpy as np
    y=np.asarray(samples,dtype=float)
    if len(y)<8000 or not np.isfinite(y).all():
        return False
    frames=y[:len(y)//320*320].reshape(-1,320)
    rms=np.sqrt(np.mean(frames**2,axis=1))
    if np.percentile(rms,90)<max(1e-5,1.8*np.percentile(rms,20)):
        return False
    power=np.abs(np.fft.rfft(frames*np.hanning(320)))**2
    band=power[:,10:129]+1e-18
    flatness=np.exp(np.log(band).mean(axis=1))/band.mean(axis=1)
    return np.mean((rms>np.median(rms)) & (flatness<.42) &
                   (band.max(axis=1)<.65*band.sum(axis=1)))>.12
