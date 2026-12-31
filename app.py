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
from engine import COUNTDOWN, render, phase, send_frame, TUNING_DEFAULTS, TUNING_RANGES, WHITE_SCOPES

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
          {"name":"Digi-Quad","ip":"","enabled":True,"hidden":[],"runs":[
            {"name":"Lower roof","count":188,"reverse":False},
            {"name":"Upper roof","count":196,"reverse":False}]},
          {"name":"Digi-Uno","ip":"","enabled":False,"hidden":[],"runs":[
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
        if enabled: total+=count
        devices.append({"name":name,"ip":ip,"enabled":enabled,"runs":normalized,"hidden":hidden})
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

def check_one(d):
    count=sum(r["count"] for r in d["runs"])
    answer={"name":d["name"],"ip":d["ip"],"expected":count,"ok":False}
    try:
        # Do not follow HTTP redirects to another host or send proxy requests.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs): return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        with opener.open(f'http://{d["ip"]}/json/info',timeout=2.8) as response:
            info=json.loads(response.read(128*1024))
        actual=info["leds"]["count"]
        answer.update({"actual":actual,"version":info.get("ver","Unknown"),"live":bool(info.get("live"))})
        if actual!=count:
            answer["message"]=f"LED count mismatch: configured {count}, WLED reports {actual}."
        elif info.get("live"):
            answer["message"]="WLED is already receiving a live stream. Stop the other sender first."
        else:
            answer.update(ok=True,message=f"Reachable · {actual} pixels · WLED {answer['version']}")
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

def frame_stats(data):
    """Snapshot of actual RGB bytes passed to the DDP sender, not a preview."""
    lit=colored=0
    for r,g,b in zip(data[0::3],data[1::3],data[2::3]):
        lit+=bool(r or g or b)
        colored+=r!=g or g!=b
    return {"pixels":len(data)//3,"lit":lit,"colored":colored,
            "peak_rgb":[max(data[i::3],default=0) for i in range(3)]}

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

def update_job(**values):
    with LOCK: JOB.update(values)

def is_busy():
    return JOB["state"] in ("preparing","waiting","running","stopping")

def worker(c,source,start_at=None):
    stats={}
    try:
        log_event("show_start",source=source,brightness=c["brightness"],fps=c["fps"],duration=c["duration"],
                  white_bursts=c.get("white_bursts"),white_scope=c.get("white_scope"),
                  controllers=[{"name":d["name"],"ip":d["ip"],"pixels":sum(r["count"] for r in d["runs"])} for d in c["controllers"] if d["enabled"]])
        checks=connections(c)
        for check in checks: log_event("controller_check",**check)
        failures=[d["name"]+": "+d["message"] for d in checks if not d["ok"]]
        if failures: raise ValueError(" | ".join(failures))
        if STOP.is_set():
            log_event("show_stopped",reason="Cancelled before streaming")
            update_job(state="stopped",message="Cancelled. No frames sent.",started=None); return
        if start_at is not None:
            update_job(state="waiting",message="Controllers verified. Waiting for countdown.")
            while time.time()<start_at:
                if STOP.wait(min(.15,max(0,start_at-time.time()))):
                    log_event("show_stopped",reason="Cancelled before countdown")
                    update_job(state="stopped",message="Cancelled. No frames sent.",started=None); return
        total=COUNTDOWN+c["duration"]
        initial=max(0,time.time()-start_at) if start_at is not None else 0
        if initial>2: raise ValueError("Countdown start was missed; show cancelled to avoid an unexpected late start.")
        base=time.monotonic()-initial
        update_job(state="running",message="Streaming DDP to WLED",started=time.time()-initial)
        sequences={}
        last_report=-5
        last_phase=None
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            frame=0
            while not STOP.is_set():
                elapsed=time.monotonic()-base
                if elapsed>=total: break
                current_phase=phase(elapsed,c["duration"])
                report=current_phase!=last_phase or elapsed-last_report>=5
                for d,data,_ in render(c,elapsed):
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
                                  **item,**frame_stats(data),target_frame=frame)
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
        JOB.update(state="preparing",message="Checking WLED controllers…",started=None,source=source)
        THREAD=threading.Thread(target=worker,args=(copy.deepcopy(c),source,start_at),daemon=True)
        THREAD.start()

def scheduler():
    global SETTINGS
    while True:
        try:
            with LOCK:
                if SETTINGS["armed"]:
                    now=time.time()
                    first=target_epoch(SETTINGS)-COUNTDOWN
                    if now>first+2:
                        updated=copy.deepcopy(SETTINGS); updated["armed"]=False
                        save_config(updated); SETTINGS=updated
                        JOB.update(state="error" if not is_busy() else JOB["state"],message="Scheduled countdown missed; disarmed.")
                    elif now>=first-5 and not is_busy():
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
            "server_time":time.time(),"target_epoch":target_epoch(SETTINGS),"countdown":COUNTDOWN,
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
                if not 0<=t<=COUNTDOWN+c["duration"]: raise ValueError("Invalid preview time.")
                rows=[r for _,_,runs in render(c,t) for r in runs]
                return self.reply({"rows":rows,"phase":phase(t,c["duration"]),"time":t})
            files={"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8")}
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
            if path=="/api/run":
                with LOCK:
                    if SETTINGS["armed"] and target_epoch(SETTINGS)-time.time()<COUNTDOWN+SETTINGS["duration"]+20:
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
                        if target_epoch(SETTINGS)-time.time()<COUNTDOWN+8:
                            raise ValueError("Choose a future time at least 18 seconds away.")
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
