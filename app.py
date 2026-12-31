"""Local-only web service, persistent configuration, one-shot scheduler."""
import copy
import datetime as dt
import http.client
import ipaddress
import json
import os
import socket
import threading
import time
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from zoneinfo import ZoneInfo
from engine import COUNTDOWN, render, phase, send_frame, TUNING_DEFAULTS, TUNING_RANGES, WHITE_SCOPES, WHITE_STYLES, lead_seconds, show_time

ROOT=Path(__file__).resolve().parent
CONFIG=Path(os.environ.get("CONFIG_PATH","/data/config.json"))
TZ="America/Vancouver"
MAX_PIXELS=3000
LOCK=threading.RLock()
STOP=threading.Event()
JOB={"state":"idle","message":"Ready. Preview is safe and does not control your lights.","started":None,"source":None}
THREAD=None
LOCAL_NETS=[ipaddress.ip_network(x) for x in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8")]
DISCOVERY_LOCK=threading.Lock()
SCAN_WORKERS=24
SCAN_TIMEOUT=1.2
LOGS=deque(maxlen=200)
DIAGNOSTIC_LOCK=threading.Lock()

def default_config():
    year=dt.datetime.now(ZoneInfo(TZ)).year+1
    return {"brightness":35,**TUNING_DEFAULTS,"duration":60,"fps":25,"timezone":TZ,
        "target":f"{year}-01-01T00:00","armed":False,
        "controllers":[
          {"name":"Digi-Quad","ip":"","enabled":True,"hidden":[],"relay_pixels":[],"runs":[
            {"name":"Lower roof","count":188,"reverse":False},
            {"name":"Upper roof","count":196,"reverse":False}]},
          {"name":"Digi-Uno","ip":"","enabled":False,"hidden":[],"relay_pixels":[],"runs":[
            {"name":"Extra run","count":50,"reverse":False}]}
        ]}

def integer(v, low, high, label):
    if type(v) is not int or not low<=v<=high: raise ValueError(f"{label} must be {low}–{high}.")
    return v

def short(v,label):
    if not isinstance(v,str) or not v.strip() or len(v)>50: raise ValueError(f"{label} needs 1–50 characters.")
    return v.strip()

def local_zone(name, date=None):
    # BC moved to permanent UTC-07:00 in March 2026. Guard against
    # stale timezone data in old Docker base images or browsers.
    if name==TZ and (date is None or date >= dt.datetime(2026,3,8,3)):
        return dt.timezone(dt.timedelta(hours=-7), "Pacific")
    return ZoneInfo(name)

def target_epoch(c):
    date=dt.datetime.fromisoformat(c["target"])
    if date.tzinfo is not None: raise ValueError("Enter a local date and time, without a timezone offset.")
    return date.replace(tzinfo=local_zone(c["timezone"],date)).timestamp()

def validate(raw):
    c={k:raw[k] for k in ("brightness","duration","fps","timezone","target","armed","controllers")}
    integer(c["brightness"],1,100,"Brightness")
    for key,(low,high,label) in TUNING_RANGES.items():
        c[key]=integer(raw.get(key,TUNING_DEFAULTS[key]),low,high,label)
    c["white_scope"]=raw.get("white_scope",TUNING_DEFAULTS["white_scope"])
    if c["white_scope"] not in WHITE_SCOPES:
        raise ValueError("Invalid white flash placement.")
    c["white_style"]=raw.get("white_style",TUNING_DEFAULTS["white_style"])
    # Upgrade the previous default press-camera mode once; preserve explicit
    # legacy style selections after the new controls have been saved.
    if "camera_rate" not in raw and c["white_style"]=="flashbulb":
        c["white_style"]="camera_drop"
    if c["white_style"] not in WHITE_STYLES:
        raise ValueError("Invalid white flash style.")
    c["cue_enabled"]=raw.get("cue_enabled",TUNING_DEFAULTS["cue_enabled"])
    if type(c["cue_enabled"]) is not bool:
        raise ValueError("Invalid one-minute warning setting.")
    integer(c["duration"],20,180,"Celebration duration")
    integer(c["fps"],10,40,"Frame rate")
    if not isinstance(c["timezone"],str) or len(c["timezone"])>80: raise ValueError("Invalid timezone.")
    try:
        if not isinstance(c["target"],str) or len(c["target"])>26: raise ValueError()
        target_epoch(c)
    except Exception as e: raise ValueError("Enter a valid local date, time and IANA timezone.") from e
    if type(c["armed"]) is not bool: raise ValueError("Invalid scheduler state.")
    if not isinstance(c["controllers"],list) or not 1<=len(c["controllers"])<=8:
        raise ValueError("Use 1–8 controllers.")
    ips=set()
    total=0
    devices=[]
    for d in c["controllers"]:
        name=short(d["name"],"Controller name")
        enabled=d["enabled"]
        if type(enabled) is not bool: raise ValueError("Invalid controller enable setting.")
        ip=d["ip"].strip()
        if ip:
            try:
                address=ipaddress.IPv4Address(ip)
                if not any(address in n for n in LOCAL_NETS): raise ValueError()
            except Exception: raise ValueError(f"{name}: enter a private IPv4 address, e.g. 10.0.0.52.")
            ip=str(address)
            if enabled and ip in ips: raise ValueError("Enabled controllers must have distinct IP addresses.")
            if enabled: ips.add(ip)
        runs=d["runs"]
        if not isinstance(runs,list) or not 1<=len(runs)<=12: raise ValueError("Use 1–12 runs per controller.")
        normalized=[]
        count=0
        for r in runs:
            n=integer(r["count"],1,2000,"Run pixel count")
            if type(r["reverse"]) is not bool: raise ValueError("Invalid run direction.")
            count+=n
            normalized.append({"name":short(r["name"],"Run name"),"count":n,"reverse":r["reverse"]})
        if count>MAX_PIXELS: raise ValueError(f"{name}: maximum {MAX_PIXELS} pixels.")
        hidden=d["hidden"]
        if not isinstance(hidden,list) or len(hidden)>count: raise ValueError("Invalid hidden pixel list.")
        hidden=sorted({integer(h,0,count-1,"Hidden pixel index") for h in hidden})
        raw_relays=d.get("relay_pixels",[])
        if not isinstance(raw_relays,list) or len(raw_relays)>count: raise ValueError("Invalid power relay pixel list.")
        relays=sorted({integer(h,0,count-1,"Power relay pixel index") for h in raw_relays})
        if set(hidden)&set(relays): raise ValueError(f"{name}: a power relay pixel cannot also be hidden.")
        if enabled: total+=count
        devices.append({"name":name,"ip":ip,"enabled":enabled,"runs":normalized,"hidden":hidden,"relay_pixels":relays})
    if total>MAX_PIXELS: raise ValueError(f"Maximum {MAX_PIXELS} enabled pixels total.")
    c["controllers"]=devices
    return c

def save_config(c):
    CONFIG.parent.mkdir(parents=True,exist_ok=True)
    temp=CONFIG.with_suffix(".tmp")
    temp.write_text(json.dumps(c,indent=2)+"\n")
    os.replace(temp,CONFIG)

def load_config():
    if CONFIG.exists(): return validate(json.loads(CONFIG.read_text()))
    c=default_config()
    save_config(c)
    return c

def require_targets(c):
    enabled=[d for d in c["controllers"] if d["enabled"]]
    if not enabled: raise ValueError("Enable at least one controller.")
    if any(not d["ip"] for d in enabled): raise ValueError("Enter an IP address for every enabled controller.")
    return enabled

def discovery_network(value):
    """Explicit, bounded scan of private IPv4 addresses only."""
    if not isinstance(value,str) or len(value)>32:
        raise ValueError("Enter a private IPv4 subnet, e.g. 10.0.0.0/24.")
    try:
        network=ipaddress.IPv4Network(value.strip(),strict=False)
    except ValueError as e:
        raise ValueError("Enter a private IPv4 subnet, e.g. 10.0.0.0/24.") from e
    if network.prefixlen<24 or not any(network.subnet_of(n) for n in LOCAL_NETS[:3]):
        raise ValueError("Scan a private IPv4 subnet of /24 or smaller (up to 256 addresses).")
    return network

def read_wled_info(ip,timeout,path="/json/info"):
    # A single read-only HTTP request to a numeric address, never following
    # redirects, forwarding credentials, resolving names or using a proxy.
    connection=http.client.HTTPConnection(ip,80,timeout=timeout)
    try:
        connection.request("GET",path,headers={"Connection":"close"})
        response=connection.getresponse()
        if response.status!=200:
            raise ValueError("WLED info unavailable.")
        raw=response.read(128*1024+1)
        if len(raw)>128*1024: raise ValueError("Info response too large.")
        info=json.loads(raw)
        if not isinstance(info,dict): raise ValueError("Invalid info response.")
        return info
    finally:
        connection.close()

def probe_wled(ip):
    """Return verified WLED identity and LED count; ignore unrelated hosts."""
    try:
        info=read_wled_info(ip,SCAN_TIMEOUT)
        name,version=info.get("name"),info.get("ver")
        count=info.get("leds",{}).get("count")
        brand=info.get("brand","")
        # Standard WLED identifies itself by brand. Compatible builds can
        # use another name but still expose the characteristic info fields.
        signature=(isinstance(brand,str) and "wled" in brand.lower()) or (
            isinstance(info.get("mac"),str) and type(info.get("udpport")) is int
            and type(info.get("fxcount")) is int and isinstance(info.get("arch"),str))
        if not signature or not isinstance(name,str) or not isinstance(version,str) or not version.strip():
            return None
        if type(count) is not int or count<1: return None
        return {"name":name.strip()[:50] or "WLED","version":version.strip()[:50],
                "ip":ip,"count":count,"live":info.get("live") is True}
    except (OSError,ValueError,TypeError,AttributeError,http.client.HTTPException):
        return None

def scan_wled(network):
    addresses=[str(ip) for ip in network.hosts()]
    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        devices=[device for device in pool.map(probe_wled,addresses) if device is not None]
    return {"network":str(network),"scanned":len(addresses),"devices":devices}

def discover(value):
    network=discovery_network(value)
    with LOCK:
        if SETTINGS["armed"] or is_busy():
            raise ValueError("Disarm the schedule and stop the show before scanning.")
        if not DISCOVERY_LOCK.acquire(blocking=False):
            raise ValueError("A WLED scan is already in progress.")
    try:
        return scan_wled(network)
    finally:
        DISCOVERY_LOCK.release()

def binary_outputs(cfg):
    """Return verified type-40 logical indexes or None if unreadable.
    Reject overlap with an ordinary light output or invalid binary ranges."""
    buses=object_field(object_field(cfg,"hw"),"led").get("ins")
    if not isinstance(buses,list) or not buses: return None
    ranges=[]
    for bus in buses:
        if not isinstance(bus,dict): return None
        start,n,typ=bus.get("start"),bus.get("len"),bus.get("type")
        if any(type(v) is not int for v in (start,n,typ)) or start<0 or n<1: return None
        if typ==40 and n!=1: raise ValueError("WLED reports an invalid binary output length.")
        ranges.append((start,start+n,typ))
    binary=sorted({a for a,b,t in ranges if t==40})
    if any(a<=i<b and t!=40 for i in binary for a,b,t in ranges):
        raise ValueError("A binary output overlaps an ordinary LED output. Verify LED Preferences.")
    return binary

def relay_guard(d,cfg,state):
    relays=d.get("relay_pixels",[])
    actual=binary_outputs(cfg)
    if actual is None:
        if relays: raise ValueError("Cannot verify configured power relay outputs. Check WLED configuration access.")
        # Preserve support for older or protected firmware, but report unknown.
        return None
    if set(actual)!=set(relays):
        if actual:
            raise ValueError(f"WLED binary output(s) {actual} must be identified before streaming. A binary LED bus is not proof of a power relay. Check its GPIO and WLED Usermods; only assign a verified power relay, never animate or hide an unknown control output.")
        raise ValueError("Configured power relay indexes are not WLED binary outputs.")
    if relays:
        live=object_field(object_field(cfg,"if"),"live")
        if live.get("rlm") is not False:
            raise ValueError("For a power relay, turn off Respect LED maps in this controller's Sync Interfaces to verify direct pixel addressing.")
        if live.get("mso") is not False or live.get("offset")!=0:
            raise ValueError("For power relay control, disable Use main segment only and set Realtime LED offset to 0.")
        addr=object_field(live,"dmx").get("addr")
        if addr is not None and addr!=1:
            raise ValueError("For power relay control, set the DMX start address to 1.")
        if state.get("on") is not True:
            raise ValueError("Turn on the lights normally in WLED and confirm the power relay is on before streaming to a relay-equipped controller.")
        if state.get("lor") != 0:
            raise ValueError("Turn off WLED live-data override before controlling a power relay.")
    return actual

def check_one(d):
    count=sum(r["count"] for r in d["runs"])
    answer={"name":d["name"],"ip":d["ip"],"expected":count,"ok":False}
    try:
        payload=read_wled_info(d["ip"],2.5,"/json/si")
        info=payload["info"]; state=payload["state"]
        actual=info["leds"]["count"]
        answer.update({"actual":actual,"version":info.get("ver","Unknown"),"live":bool(info.get("live"))})
        if actual!=count:
            answer["message"]=f"LED count mismatch: configured {count}, WLED reports {actual}."
        elif info.get("live"):
            answer["message"]="WLED is already receiving a live stream. Stop the other sender first."
        else:
            try: config=read_wled_info(d["ip"],2.5,"/json/cfg")
            except (OSError,ValueError,KeyError,TypeError,AttributeError,http.client.HTTPException): config={}
            try: binary=relay_guard(d,config,state)
            except ValueError as e:
                answer["message"]=str(e)
                return answer
            answer.update(ok=True,message=f"Reachable · {actual} pixels · WLED {answer['version']}",relay_pixels=binary)
            if binary is None: answer["message"]+=" · power relay outputs not verified"
    except Exception as e:
        answer["message"]=f"Cannot verify WLED ({type(e).__name__}). Check IP and Wi-Fi."
    return answer

def connections(c):
    devices=require_targets(c)
    with ThreadPoolExecutor(max_workers=min(8,len(devices))) as pool:
        return list(pool.map(check_one,devices))

def log_event(event, **fields):
    # Keep the same bounded, readable events in the UI and Docker stdout.
    line=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")+" "+event+" "+json.dumps(fields,ensure_ascii=True,separators=(",",":"))
    with LOCK:
        LOGS.append(line)
        print(line,flush=True)

def frame_stats(data,relay_pixels=()):
    """Summarize physical LED colour bytes separately from binary outputs."""
    lit=colored=0; peaks=[0,0,0]; relays=set(relay_pixels)
    for i,(r,g,b) in enumerate(zip(data[0::3],data[1::3],data[2::3])):
        if i in relays: continue
        lit+=bool(r or g or b)
        colored+=r!=g or g!=b
        peaks=[max(peaks[0],r),max(peaks[1],g),max(peaks[2],b)]
    return {"pixels":len(data)//3,"lit":lit,"colored":colored,"peak_rgb":peaks,
            "relay_pixels":sorted(relays),
            "relays_on":[i for i in sorted(relays) if any(data[i*3:i*3+3])]}

def diagnostic_one(d):
    """GET only: WLED can report realtime mode/source, but not a DDP ACK."""
    result={"name":d["name"],"ip":d["ip"],"expected_pixels":sum(r["count"] for r in d["runs"])}
    try:
        payload=read_wled_info(d["ip"],2.0,"/json/si")
        info=payload["info"]; state=payload["state"]
        leds=info.get("leds",{}); wifi=info.get("wifi",{})
        result.update(reachable=True,pixels=leds.get("count"),version=info.get("ver"),
                      live=info.get("live"),live_mode=info.get("lm"),source_ip=info.get("lip"),
                      brightness=state.get("bri"),on=state.get("on"),live_override=state.get("lor"),
                      rssi=wifi.get("rssi"),wled_fps=leds.get("fps"),uptime=info.get("uptime"),
                      rgbw=leds.get("rgbw"),power_ma=leds.get("pwr"),max_power_ma=leds.get("maxpwr"))
    except (OSError,ValueError,KeyError,TypeError,AttributeError,http.client.HTTPException) as e:
        result.update(reachable=False,error=type(e).__name__)
    log_event("wled_status",**result)
    return result

def diagnostics(c):
    devices=require_targets(c)
    if not DIAGNOSTIC_LOCK.acquire(blocking=False):
        raise ValueError("A WLED status check is already running.")
    try:
        with ThreadPoolExecutor(max_workers=min(8,len(devices))) as pool:
            return list(pool.map(diagnostic_one,devices))
    finally:
        DIAGNOSTIC_LOCK.release()

def object_field(obj,key):
    value=obj.get(key) if isinstance(obj,dict) else None
    return value if isinstance(value,dict) else {}

def setup_check_one(d,enabled_ips):
    """Inspect selected WLED settings, never return or log the raw config."""
    expected=sum(r["count"] for r in d["runs"])
    result={"name":d["name"],"ip":d["ip"],"enabled":d["enabled"],"expected_pixels":expected,
            "actual_pixels":None,"checks":[],"outputs":[]}
    def finding(level,label,message):
        result["checks"].append({"level":level,"label":label,"message":message})
    def finish():
        levels={f["level"] for f in result["checks"]}
        result["status"]="error" if "error" in levels else "review" if "warning" in levels or "unknown" in levels else "pass"
        if not d["ip"] and not d["enabled"]: result["status"]="skipped"
        log_event("controller_setup",**result)
        return result

    ip=d["ip"]
    if not ip:
        finding("error" if d["enabled"] else "info","IP address","Set an IP address." if d["enabled"] else "Disabled and not assigned an IP.")
        return finish()
    try:
        payload=read_wled_info(ip,2.5,"/json/si")
        info=object_field(payload,"info")
        state=object_field(payload,"state")
        leds=object_field(info,"leds")
        actual=leds.get("count")
        if type(actual) is not int or actual<1: raise ValueError("Invalid WLED LED count.")
        result["actual_pixels"]=actual
        version=info.get("ver")
        finding("pass","Reachability","WLED responds"+(" · firmware "+version[:50] if isinstance(version,str) else "")+".")
        finding("pass" if actual==expected else "error","Logical pixel count",
                f"Midnight Show: {expected}; WLED: {actual}." + ("" if actual==expected else " Correct your run counts before testing."))
        live=info.get("live")
        if live is True:
            finding("warning","Existing realtime stream","WLED is receiving realtime data. Stop other senders or allow the previous stream to time out before testing.")
        elif live is False:
            finding("pass","Existing realtime stream","No active realtime stream reported.")
        else:
            finding("unknown","Existing realtime stream","Firmware did not report realtime status.")
        lor=state.get("lor")
        if type(lor) is int and lor in (0,1,2):
            finding("pass" if lor==0 else "error","Realtime override",
                    "Off (0)." if lor==0 else f"Override mode {lor} is active. Disable live-data override in WLED to accept the show.")
        else:
            finding("unknown","Realtime override","Check that live-data override is off in WLED.")
        rssi=object_field(info,"wifi").get("rssi")
        if type(rssi) is int and -120<=rssi<0:
            finding("warning" if rssi<=-75 else "info","Wi-Fi signal",
                    f"{rssi} dBm."+(" Weak signal may cause missing or uneven frames." if rssi<=-75 else ""))
        if state.get("on") is False:
            finding("warning","WLED power state","WLED reports off. Ensure the LED power supply/output is active before a test.")
        if leds.get("rgbw") is True:
            finding("info","Colour channels","RGBW detected. Midnight Show streams RGB; WLED handles white-channel behaviour based on its LED settings.")
    except (OSError,ValueError,KeyError,TypeError,AttributeError,http.client.HTTPException) as e:
        finding("error","Reachability",f"Could not read WLED state and info ({type(e).__name__}). Check the IP, power and network.")
        return finish()

    try:
        cfg=read_wled_info(ip,2.5,"/json/cfg")
    except (OSError,ValueError,KeyError,TypeError,AttributeError,http.client.HTTPException):
        cfg={}
    live_cfg=object_field(object_field(cfg,"if"),"live")
    if not live_cfg:
        finding("unknown","Realtime configuration","Settings not available through the API. Open WLED → Config → Sync Interfaces and verify realtime settings manually.")
    else:
        recv=live_cfg.get("en")
        if type(recv) is bool:
            finding("pass" if recv else "warning","Receive UDP realtime",
                    "Enabled." if recv else "Disabled. Enable Receive UDP realtime in Sync Interfaces for normal network realtime use.")
        else: finding("unknown","Receive UDP realtime","Setting not reported; check Sync Interfaces.")
        mso=live_cfg.get("mso")
        if type(mso) is bool:
            finding("warning" if mso else "pass","Main segment only",
                    "Enabled. Realtime output is limited to the main segment; disable to address the entire logical strip." if mso else "Disabled; the stream can address the whole logical strip.")
        else: finding("unknown","Main segment only","Setting not reported; check Sync Interfaces.")
        off=live_cfg.get("offset")
        if type(off) is int:
            finding("pass" if off==0 else "warning","Realtime LED offset",
                    f"{off} pixels."+(" Verify this deliberate offset against your Midnight Show mapping." if off else ""))
        else: finding("unknown","Realtime LED offset","Setting not reported; confirm it is 0 unless deliberately offset.")
        mapping=live_cfg.get("rlm")
        if mapping is True:
            finding("info","Respect LED maps","Enabled. Confirm your WLED LED map matches the expected logical layout; keep intentional mapping.")
        timeout=live_cfg.get("timeout")
        if type(timeout) is int and timeout>=0:
            ms=timeout*100
            finding("warning" if ms<500 or ms>=10000 else "pass","Realtime timeout",
                    f"{ms} ms."+(" A very short timeout can interrupt playback on packet loss." if ms<500 else " A long timeout may delay return to your preset." if ms>=10000 else ""))
        gamma=live_cfg.get("no-gc")
        if type(gamma) is bool:
            finding("info","Realtime gamma correction","Disabled." if gamma else "Enabled; gamma correction can make lower channel values appear dimmer.")
        forced=live_cfg.get("maxbri")
        if type(forced) is bool:
            finding("info","Force max brightness","Enabled. WLED ignores its regular brightness slider for realtime; keep current limits appropriate." if forced else "Disabled. WLED's regular brightness can additionally reduce the incoming stream.")
    brightness=state.get("bri")
    if type(brightness) is int and 0<=brightness<=255:
        weak=brightness<64 and live_cfg.get("maxbri") is not True
        finding("warning" if weak else "info","WLED brightness",
                f"{brightness}/255 ({round(brightness/255*100)}%)."+(" Low WLED brightness may make colour frames barely visible. Check at conservative output levels." if weak else ""))
    hw_led=object_field(object_field(cfg,"hw"),"led")
    limit=leds.get("maxpwr",hw_led.get("maxpwr"))
    if type(limit) is int and limit>=0:
        finding("warning" if limit==0 else "info","Reported current limit",
                f"{limit} mA global limit reported." if limit else "No global current limit reported. Verify per-output limits and power supply ratings; do not raise limits blindly.")

    buses=hw_led.get("ins")
    if not isinstance(buses,list):
        finding("unknown","LED output layout","Output definitions not available. Verify start indexes, lengths, LED types and colour order in LED Preferences.")
    else:
        for bus in buses[:32]:
            if not isinstance(bus,dict): continue
            start,n,typ=bus.get("start"),bus.get("len"),bus.get("type")
            if type(start) is not int or type(n) is not int or type(typ) is not int or start<0 or n<1: continue
            network=80<=typ<=95
            row={"start":start,"end":start+n-1,"count":n,"type":typ,"network":network}
            if network:
                pins=bus.get("pin")
                if isinstance(pins,list) and len(pins)>=4 and all(type(v) is int and 0<=v<=255 for v in pins[:4]):
                    target=str(ipaddress.IPv4Address(bytes(pins[:4])))
                    if any(ipaddress.IPv4Address(target) in net for net in LOCAL_NETS[:3]):
                        row["target"]=target
                        if d["enabled"] and target in enabled_ips:
                            finding("warning","Duplicate network target",f"Pixels {start}–{start+n-1} are forwarded to {target}, which is also enabled directly in Midnight Show. Disable its separate entry if this controller already drives it.")
                finding("info","Virtual network output",
                        f"Logical pixels {start}–{start+n-1} are sent to a network output"+(f" at {row['target']}." if "target" in row else "."))
            if start+n>actual:
                finding("warning","Output index range",f"Output {start}–{start+n-1} exceeds WLED's reported logical count {actual}. Verify LED Preferences.")
            if typ==40:
                row["binary"]=True
                pins=bus.get("pin")
                if isinstance(pins,list) and pins and type(pins[0]) is int and 0<=pins[0]<=255:
                    row["gpio"]=pins[0]
                gpio=f" on GPIO {row['gpio']}" if "gpio" in row else ""
                finding("info","Binary on/off output",f"Logical pixel {start}{gpio} is a control output, not an LED. Check its purpose in LED Preferences; QuinLED Multi-Relay is configured separately in Usermods.")
            result["outputs"].append(row)
        if not result["outputs"]:
            finding("unknown","LED output layout","No recognizable LED output ranges reported. Verify LED Preferences manually.")
        else:
            finding("info","LED output layout",f"{len(result['outputs'])} output(s) reported. Physical wiring and colour order still require a visual test.")
    # Pin ownership helps distinguish the dedicated WLED relay from a binary LED bus.
    relay=object_field(object_field(cfg,"hw"),"relay")
    pin=relay.get("pin")
    if type(pin) is int and 0<=pin<255:
        finding("info","WLED dedicated relay",f"GPIO {pin} reported. This is separate from the logical LED stream.")
    mods=object_field(cfg,"um")
    if any("relay" in str(key).lower() for key in mods):
        finding("info","Relay usermod","Relay-related usermod configuration reported. Check Usermods for power relay assignments; the animation does not directly toggle usermod relays.")
    try:
        binary=relay_guard(d,cfg,state)
        if binary:
            finding("pass","Power relay protection",f"Confirmed binary indexes {binary}; held on independently of animation.")
        elif binary is None:
            finding("unknown","Power relay verification","Unable to inspect output types. Confirm no binary power outputs are being animated.")
    except ValueError as e:
        finding("error","Power relay protection",str(e))
    return finish()

def setup_checks(c):
    # Include disabled configured devices so they can be verified before enabling;
    # never contact an address outside the validated saved controller list.
    devices=c["controllers"]
    enabled_ips={d["ip"] for d in devices if d["enabled"] and d["ip"]}
    if not DIAGNOSTIC_LOCK.acquire(blocking=False):
        raise ValueError("A WLED status check is already running.")
    try:
        with ThreadPoolExecutor(max_workers=min(8,len(devices))) as pool:
            return list(pool.map(lambda d:setup_check_one(d,enabled_ips),devices))
    finally:
        DIAGNOSTIC_LOCK.release()

def update_job(**values):
    with LOCK: JOB.update(values)

def is_busy():
    return JOB["state"] in ("preparing","waiting","running","stopping")

def worker(c,source,start_at=None):
    stats={}
    try:
        log_event("show_start",source=source,brightness=c["brightness"],fps=c["fps"],duration=c["duration"],lead_seconds=lead_seconds(c),white_style=c["white_style"],
                  white_bursts=c.get("white_bursts"),white_scope=c.get("white_scope"),
                  controllers=[{"name":d["name"],"ip":d["ip"],"pixels":sum(r["count"] for r in d["runs"]),"relay_pixels":d.get("relay_pixels",[])} for d in c["controllers"] if d["enabled"]])
        checks=connections(c)
        for check in checks: log_event("controller_check",**check)
        failures=[d["name"]+": "+d["message"] for d in checks if not d["ok"]]
        if failures: raise ValueError(" | ".join(failures))
        if STOP.is_set():
            log_event("show_stopped",reason="Cancelled before streaming")
            update_job(state="stopped",message="Cancelled. No frames sent.",started=None); return
        if start_at is not None:
            update_job(state="waiting",message="Controllers verified. Waiting for first show cue.")
            while time.time()<start_at:
                if STOP.wait(min(.15,max(0,start_at-time.time()))):
                    log_event("show_stopped",reason="Cancelled before first show cue")
                    update_job(state="stopped",message="Cancelled. No frames sent.",started=None); return
        total=lead_seconds(c)+c["duration"]
        initial=max(0,time.time()-start_at) if start_at is not None else 0
        if initial>2: raise ValueError("Show start was missed; show cancelled to avoid an unexpected late start.")
        base=time.monotonic()-initial
        update_job(state="running",message="Streaming DDP to WLED",started=time.time()-initial,total_seconds=total)
        sequences={}
        last_report=-5
        last_phase=None
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            frame=0
            while not STOP.is_set():
                elapsed=time.monotonic()-base
                if elapsed>=total: break
                t=show_time(c,elapsed)
                current_phase=phase(t,c["duration"],c)
                report=current_phase!=last_phase or elapsed-last_report>=5
                frames=render(c,t)
                for d,data,_ in frames:
                    ip=d["ip"]
                    item=stats.setdefault(ip,{"name":d["name"],"ip":ip,"frames_sent":0,"datagrams_sent":0,"colored_frames_sent":0})
                    try:
                        sequences[ip]=send_frame(sock,data,ip,sequences.get(ip,1))
                    except OSError as e:
                        log_event("ddp_send_error",name=d["name"],ip=ip,error=str(e))
                        raise
                    item["frames_sent"]+=1
                    # Count a frame as coloured if any RGB triplet differs,
                    # even if the periodic snapshot happens to hit a white flash.
                    item["colored_frames_sent"]+=bool(data[0::3]!=data[1::3] or data[1::3]!=data[2::3])
                    item["datagrams_sent"]+=(len(data)+1439)//1440
                    if report:
                        log_event("ddp_frame",elapsed_s=round(elapsed,2),phase=current_phase,
                                  **item,**frame_stats(data,d.get("relay_pixels",[])),target_frame=frame)
                if report:
                    last_report=elapsed
                    last_phase=current_phase
                frame=max(frame+1,int(elapsed*c["fps"])+1)
                STOP.wait(max(0,base+frame/c["fps"]-time.monotonic()))
        message="Stopped sending. WLED resumes after its realtime timeout." if STOP.is_set() else "Show complete. WLED resumes after its realtime timeout."
        log_event("show_stopped" if STOP.is_set() else "show_complete",controllers=list(stats.values()))
        update_job(state="stopped" if STOP.is_set() else "complete",message=message,started=None)
    except Exception as e:
        log_event("show_error",error=str(e),controllers=list(stats.values()))
        update_job(state="error",message=str(e)+" No further frames will be sent.",started=None)

def start(c,source,start_at=None):
    global THREAD
    with LOCK:
        if is_busy(): raise ValueError("A show is already running or preparing.")
        if DISCOVERY_LOCK.locked(): raise ValueError("Wait for the WLED scan to finish.")
        require_targets(c)
        STOP.clear()
        JOB.update(state="preparing",message="Checking WLED controllers…",started=None,source=source,total_seconds=lead_seconds(c)+c["duration"])
        THREAD=threading.Thread(target=worker,args=(copy.deepcopy(c),source,start_at),daemon=True)
        THREAD.start()

def scheduler():
    global SETTINGS
    while True:
        try:
            with LOCK:
                if SETTINGS["armed"]:
                    now=time.time()
                    first=target_epoch(SETTINGS)-lead_seconds(SETTINGS)
                    if now>first+2:
                        updated=copy.deepcopy(SETTINGS); updated["armed"]=False
                        save_config(updated); SETTINGS=updated
                        JOB.update(state="error" if not is_busy() else JOB["state"],message="Scheduled show cue missed; disarmed.")
                    elif now>=first-8 and not is_busy():
                        c=copy.deepcopy(SETTINGS); c["armed"]=False
                        save_config(c); SETTINGS=c
                        # Disarm before starting so a restart cannot replay the show.
                        start(c,"schedule",first)
        except Exception as e:
            update_job(state="error",message=f"Scheduler: {e}")
        time.sleep(.15)

def state():
    with LOCK:
        return {"config":copy.deepcopy(SETTINGS),"job":copy.deepcopy(JOB),
            "server_time":time.time(),"target_epoch":target_epoch(SETTINGS),"countdown":COUNTDOWN,"lead_seconds":lead_seconds(SETTINGS),
            "local_offset":int(dt.datetime.now(local_zone(SETTINGS["timezone"])).utcoffset().total_seconds())}

class Handler(BaseHTTPRequestHandler):
    def log_message(self,format,*args):
        if not self.path.startswith(("/api/preview","/api/status","/api/logs")): super().log_message(format,*args)
    def reply(self,obj,status=200):
        data=json.dumps(obj,separators=(",",":")).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        parts=urlsplit(self.path)
        try:
            if parts.path=="/api/status": return self.reply(state())
            if parts.path=="/api/logs":
                with LOCK: logs=list(LOGS)
                return self.reply({"logs":logs})
            if parts.path=="/api/preview":
                with LOCK: c=copy.deepcopy(SETTINGS)
                t=float(parse_qs(parts.query).get("t",["0"])[0])
                full=parse_qs(parts.query).get("full",["0"])[0]=="1"
                limit=(lead_seconds(c) if full else COUNTDOWN)+c["duration"]
                if not 0<=t<=limit: raise ValueError("Invalid preview time.")
                clock=show_time(c,t) if full else t
                rows=[r for _,_,runs in render(c,clock) for r in runs]
                return self.reply({"rows":rows,"phase":phase(clock,c["duration"],c),"time":t})
            files={"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8"),
                   "/fonts/handbook-display.ttf":("fonts/handbook-display.ttf","font/ttf"),
                   "/fonts/handbook-regular.ttf":("fonts/handbook-regular.ttf","font/ttf"),
                   "/fonts/handbook-bold.ttf":("fonts/handbook-bold.ttf","font/ttf")}
            if parts.path not in files: return self.reply({"error":"Not found"},404)
            filename,mime=files[parts.path]
            body=(ROOT/"static"/filename).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Cache-Control","no-cache")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers(); self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as e: self.reply({"error":str(e)},400)
    def do_POST(self):
        global SETTINGS
        try:
            if self.headers.get("Content-Type","").split(";")[0].strip()!="application/json":
                return self.reply({"error":"JSON required."},415)
            origin=self.headers.get("Origin")
            if origin and urlsplit(origin).netloc!=self.headers.get("Host"):
                return self.reply({"error":"Cross-origin request denied."},403)
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=100000: raise ValueError("Invalid request size.")
            payload=json.loads(self.rfile.read(length))
            path=urlsplit(self.path).path
            if path=="/api/config":
                c=validate(payload)
                with LOCK:
                    if is_busy(): raise ValueError("Stop the running show before changing settings.")
                    if SETTINGS["armed"]: raise ValueError("Disarm the schedule before editing settings.")
                    c["armed"]=False
                    save_config(c); SETTINGS=c
                return self.reply(state())
            if path=="/api/discover":
                if not isinstance(payload,dict): raise ValueError("Enter a network to scan.")
                return self.reply(discover(payload.get("network")))
            if path=="/api/check":
                with LOCK: c=copy.deepcopy(SETTINGS)
                return self.reply({"checks":connections(c)})
            if path=="/api/diagnostics":
                with LOCK: c=copy.deepcopy(SETTINGS)
                return self.reply({"controllers":diagnostics(c)})
            if path=="/api/setup-check":
                with LOCK:
                    if is_busy(): raise ValueError("Stop the live show before checking configuration.")
                    c=copy.deepcopy(SETTINGS)
                return self.reply({"controllers":setup_checks(c)})
            if path=="/api/relay-test":
                return self.reply({"error":"Live relay test removed. Use the read-only Check controller setup instead."},410)
            if path=="/api/run":
                with LOCK:
                    if SETTINGS["armed"] and target_epoch(SETTINGS)-time.time()<2*lead_seconds(SETTINGS)+SETTINGS["duration"]+20:
                        raise ValueError("Scheduled show is imminent. Disarm before running a test.")
                    start(SETTINGS,"manual")
                return self.reply(state())
            if path=="/api/stop":
                with LOCK:
                    if is_busy():
                        STOP.set(); JOB["state"]="stopping"; JOB["message"]="Stopping stream…"
                return self.reply(state())
            if path in ("/api/arm","/api/disarm"):
                with LOCK:
                    if path=="/api/arm":
                        if DISCOVERY_LOCK.locked(): raise ValueError("Wait for the WLED scan to finish.")
                        require_targets(SETTINGS)
                        if is_busy(): raise ValueError("Stop the current show before arming.")
                        if target_epoch(SETTINGS)-time.time()<lead_seconds(SETTINGS)+8:
                            raise ValueError(f"Choose a future time at least {lead_seconds(SETTINGS)+8} seconds away.")
                    c=copy.deepcopy(SETTINGS)
                    c["armed"]=path=="/api/arm"
                    save_config(c); SETTINGS=c
                return self.reply(state())
            return self.reply({"error":"Not found"},404)
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as e: self.reply({"error":str(e)},400)

if __name__=="__main__":
    SETTINGS=load_config()
    threading.Thread(target=scheduler,daemon=True).start()
    port=int(os.environ.get("PORT","8099"))
    log_event("server_started",port=port)
    ThreadingHTTPServer(("0.0.0.0",port),Handler).serve_forever()
