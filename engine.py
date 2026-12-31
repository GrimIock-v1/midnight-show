"""Deterministic, time-based RGB show renderer and DDP transport."""
import colorsys
import math
import struct
from functools import lru_cache

COUNTDOWN = 10
PALETTE = [(255,49,95), (25,205,255), (255,190,24), (155,62,255), (40,255,145), (255,110,30)]
GOLD = (255,178,42)
SILVER = (195,225,255)
WHITE = (255,255,255)
WHITE_BURST_RELEASE = .42
WHITE_BURST_RISE = .14
WHITE_MIN_INTERVAL_MS = 750
CUE_LEAD = 60
CUE_DURATION = 6
CUE_COLORS = ((25,205,255),(215,40,255),GOLD)
FLASHBULB_RISE = .035
FLASHBULB_GAPS = (1.0,1.0,1.25,2.0)
# Shared defaults for newly created and older saved configurations.
TUNING_DEFAULTS = {
    "white_bursts": 100, "white_interval_ms": 1250, "white_hold_ms": 250,
    "white_scope": "opening_finale", "white_style": "camera_drop", "white_tail_ms": 550,
    "camera_rate": 65, "camera_intro_ms": 2000, "camera_spread": 11,
    "camera_tail_ms": 275, "drop_bpm": 128,
    "cue_enabled": True, "motion_speed": 125, "color_energy": 110,
}
WHITE_STYLES = ("camera_drop", "flashbulb", "regular")
WHITE_SCOPES = ("opening", "opening_finale", "throughout")
TUNING_RANGES = {
    "white_bursts": (0, 100, "White flash strength"),
    "white_interval_ms": (WHITE_MIN_INTERVAL_MS, 5000, "White flash interval (ms)"),
    "white_hold_ms": (100, 400, "White flash hold (ms)"),
    "white_tail_ms": (150, 1000, "Flashbulb tail (ms)"),
    "camera_rate": (30, 70, "Localized pops per second (tenths)"),
    "camera_intro_ms": (1000, 3000, "Camera opening duration (ms)"),
    "camera_spread": (3, 15, "Camera burst width (pixels)"),
    "camera_tail_ms": (150, 400, "Camera burst tail (ms)"),
    "drop_bpm": (100, 150, "Club rhythm BPM"),
    "motion_speed": (50, 200, "Color animation speed"),
    "color_energy": (50, 150, "Color intensity"),
}

def clamp(v):
    return max(0.0, min(1.0, v))

def pulse(x, c, width):
    return math.exp(-((x-c)/width)**2)

def hsv(h, s=0.94, v=1):
    return tuple(255*c for c in colorsys.hsv_to_rgb(h % 1,s,clamp(v)))

def lead_seconds(config):
    return CUE_LEAD if config.get("cue_enabled",True) else COUNTDOWN

def show_time(config,elapsed):
    """Translate elapsed stream/preview time to the original countdown clock."""
    return elapsed-lead_seconds(config)+COUNTDOWN

def phase(t, duration, config=None):
    if t < 0:
        return "One-minute warning" if t < -(CUE_LEAD-COUNTDOWN-CUE_DURATION) else "Get ready"
    if t < COUNTDOWN:
        return "Countdown"
    p = (t-COUNTDOWN)/duration
    if p < .23:
        if config and config.get("white_style",TUNING_DEFAULTS["white_style"])=="camera_drop":
            return "Camera flashbulbs" if t-COUNTDOWN<config.get("camera_intro_ms",2000)/1000 else "Club drop"
        return "Midnight fireworks"
    if p < .48: return "Prismatic chase"
    if p < .74: return "Comet storm"
    if p < .96: return "Golden finale"
    if p < 1: return "Fade out"
    return "Complete"

def blend(*layers):
    return tuple(min(255, sum(c[i]*a for c,a in layers)) for i in range(3))

@lru_cache(maxsize=128)
def positions(count, reverse):
    return tuple((count-1-i if reverse else i)/max(1,count-1) for i in range(count))

def smoothstep(v):
    v=clamp(v)
    return v*v*(3-2*v)

def white_burst_release(interval_ms,hold_ms):
    # Retain the original fade at normal settings and reserve at least 80 ms
    # between full envelopes even at the fastest permitted cadence.
    interval=max(WHITE_MIN_INTERVAL_MS,interval_ms)/1000
    return min(WHITE_BURST_RELEASE,max(.05,interval-hold_ms/1000-WHITE_BURST_RISE-.08))

@lru_cache(maxsize=128)
def white_burst_times(duration, interval_ms=1250, hold_ms=250, scope="opening_finale"):
    """Full envelopes inside the selected phases, on one global time grid."""
    interval=max(WHITE_MIN_INTERVAL_MS, interval_ms)/1000
    release=white_burst_release(interval_ms,hold_ms)
    hold=hold_ms/1000
    windows=[(0, duration*.23)]
    if scope=="opening_finale":
        windows.append((duration*.74, duration*.96))
    elif scope=="throughout":
        windows=[(0, duration*.96)]
    peaks=[]
    for n in range(int(duration*.96/interval)+1):
        peak=n*interval
        left=max(0,peak-WHITE_BURST_RISE)
        right=peak+hold+release
        if any(left>=a-1e-9 and right<=b+1e-9 for a,b in windows):
            peaks.append(peak)
    return tuple(peaks)

def white_burst_mix(s, duration=60, interval_ms=1250, hold_ms=250, scope="opening_finale"):
    """Synchronized white flashes with a brief hold and smooth fade."""
    if s < 0 or s >= duration*.96: return 0
    hold=hold_ms/1000
    release=white_burst_release(interval_ms,hold_ms)
    for center in white_burst_times(duration,interval_ms,hold_ms,scope):
        age=s-center
        if center>0 and -WHITE_BURST_RISE <= age < 0:
            return smoothstep(1+age/WHITE_BURST_RISE)
        if 0 <= age < hold: return 1
        if hold <= age < hold+release:
            return 1-smoothstep((age-hold)/release)
    return 0

@lru_cache(maxsize=128)
def flashbulb_events(duration,interval_ms,hold_ms,tail_ms,scope):
    """Four-hit camera cadence: three sharp pops and a longer fourth afterglow.
    Each full envelope fits its phase and is separated from the next by a gap.
    """
    interval=max(WHITE_MIN_INTERVAL_MS,interval_ms)/1000
    hold=hold_ms/1000
    windows=[(0,duration*.23)]
    if scope=="opening_finale": windows.append((duration*.74,duration*.96))
    elif scope=="throughout": windows=[(0,duration*.96)]
    events=[]
    for start,end in windows:
        # First peak is at midnight; the finale begins with its own fresh cluster.
        peak=start+(FLASHBULB_RISE if start else 0)
        n=0
        while peak+hold<=end:
            gap=interval*FLASHBULB_GAPS[n%4]
            tail=min(tail_ms/1000*(1.65 if n%4==3 else .72),
                     gap-hold-FLASHBULB_RISE-.10)
            if peak+hold+tail<=end+1e-9:
                events.append((peak,hold,tail))
            peak+=gap
            n+=1
    return tuple(events)

def flashbulb_mix(s,duration,interval_ms,hold_ms,tail_ms,scope):
    if s<0 or s>=duration*.96: return 0
    for peak,hold,tail in flashbulb_events(duration,interval_ms,hold_ms,tail_ms,scope):
        age=s-peak
        if peak>0 and -FLASHBULB_RISE<=age<0:
            return smoothstep(1+age/FLASHBULB_RISE)
        if 0<=age<hold: return 1
        if hold<=age<hold+tail:
            # Abrupt flash, then a fast initial fall and lingering light.
            return (1-(age-hold)/tail)**2
    return 0

@lru_cache(maxsize=128)
def camera_events(lengths,excluded,rate_tenths,intro_ms,spread,device_number):
    """One burst per spatial cell. Each cell is used once in the opening.
    Layout is deterministic, has no recurring hot spots, and respects output boundaries.
    """
    total=sum(lengths)
    blocked=set(excluded)
    visible=[i for i in range(total) if i not in blocked]
    duration=intro_ms/1000
    nominal=math.ceil(rate_tenths/10*duration-1e-9)
    n=min(nominal,len(visible))
    if not n: return ()
    # Keep a burst small even on short strips; cells are disjoint.
    width=min(spread,max(1,int(len(visible)*.09)))
    bounds=[]
    start=0
    for length in lengths:
        bounds.append((start,start+length-1))
        start+=length
    step=max(1,int(n*.38))
    while math.gcd(step,n)!=1: step-=1
    events=[]
    for k in range(n):
        cell=(k*step+n//2+device_number*3)%n
        a,b=cell*len(visible)//n,(cell+1)*len(visible)//n
        first,last=visible[a],visible[b-1]
        center=visible[(a+b-1)//2]
        run_start,run_end=next(pair for pair in bounds if pair[0]<=center<=pair[1])
        lo=max(first,run_start,center-(width-1)//2)
        hi=min(last,run_end,center+width//2)
        events.append((k*10/rate_tenths if n==nominal else k*duration/n,center,lo,hi))
    return tuple(events)

def camera_overlay(s,controller,tuning,device_number):
    duration=tuning["camera_intro_ms"]/1000
    if not 0<=s<duration or not tuning["white_bursts"]: return {}
    excluded=tuple(sorted(set(controller["hidden"])|set(controller.get("relay_pixels",[]))))
    events=camera_events(tuple(r["count"] for r in controller["runs"]),excluded,
                         tuning["camera_rate"],tuning["camera_intro_ms"],tuning["camera_spread"],device_number)
    tail=tuning["camera_tail_ms"]/1000
    result={}
    blocked=set(excluded)
    for start,center,lo,hi in events:
        life=min(tail,duration-start)
        age=s-start
        if not 0<=age<life: continue
        f=age/life
        # One very bright core, spreading out across the cell with a soft tail.
        span=max(center-lo,hi-center)
        radius=.5+(span+.3)*smoothstep(f/.54)
        strength=(1-f)**1.2
        for i in range(lo,hi+1):
            if i in blocked: continue
            weight=clamp(radius-abs(i-center)+.5)
            if weight>0:
                result[i]=strength*weight
    return result

def club_color(s,x,row,motion_speed,bpm):
    """Beat-like moving colour, not a blank/all-white strobe."""
    beat=s*bpm/60
    # A rounded bass hit, never a global off/on blink.
    frac=beat%1
    kick=(.5+.5*math.cos(2*math.pi*frac))**2
    direction=1 if row%2==0 else -1
    travel=beat*.48*motion_speed/100*direction
    rainbow=hsv(x*.9-travel*.18+row*.21,.94)
    neon=hsv(x*1.1+travel*.32+row*.27+.32,.96)
    # Wide overlapping saturated bands run in opposite directions.
    beam=(.5+.5*math.sin(2*math.pi*(x*2.1-travel+row*.19)))**2
    counter=(.5+.5*math.sin(2*math.pi*(x*1.65+travel*.72+row*.31)))**4
    edge=pulse(abs(x-.5),frac*.58,.055)*((1-frac)**.5)
    return blend((rainbow,.36+.35*beam+.16*kick),
                 (neon,.65*counter+.29*edge),
                 ((100,220,255),.11*edge))

def later_camera_white(s,duration,tuning):
    # Local camera mode never overlays full-strip pulses on top of the opening
    # or beat drop. Retain the existing slow white accents in selected later phases.
    scope=tuning["white_scope"]
    if scope=="opening" or s<duration*(.74 if scope=="opening_finale" else .23):
        return 0
    return flashbulb_mix(s,duration,tuning["white_interval_ms"],tuning["white_hold_ms"],
                        tuning["white_tail_ms"],scope)

def cue_color(t,x):
    elapsed=t+CUE_LEAD-COUNTDOWN
    if elapsed>=CUE_DURATION: return tuple(v*.22 for v in GOLD)
    # Three two-second bursts roll simultaneously from each run's center.
    index=min(2,max(0,int(elapsed/2)))
    f=max(0,elapsed-index*2)
    radius=min(.57,f*.38)
    dist=abs(x-.5)
    edge=pulse(dist,radius,.048)*clamp((2-f)/.35)
    trail=clamp((radius-dist)*12)*clamp((2-f)/.60)
    center=pulse(dist,0,.055)*clamp(1-f*3)
    return blend((CUE_COLORS[index],.76*edge+.42*trail+.80*center),(WHITE,.23*edge),(GOLD,.12))

def color_at(t, duration, x, row, motion_speed=125):
    if t < 0:
        return cue_color(t,x)
    if t < COUNTDOWN:
        tick = int(max(0,t))
        f = max(0,t)-tick
        # Each second builds the line; a smooth pulse moves outward from its center.
        progress = (tick+1)/COUNTDOWN
        fill = clamp((progress/2 - abs(x-.5))*45+.5)
        ring = pulse(abs(x-.5),f*.56,.04)*((1-f)**.5)
        return blend((GOLD,.12*fill+.83*ring), (SILVER,.15*ring))
    s = t-COUNTDOWN
    p = s/duration
    if p>=1: return (0,0,0)
    speed=motion_speed/100
    if p<.23:
        s*=speed
        # Saturated colour wash and overlapping, expanding bursts between white hits.
        wash=hsv(x*.85-s*.23+row*.19,.97)
        motion=.5+.5*math.sin(2*math.pi*(x*2+s*.78+row*.22))
        layers=[(wash,.11+.16*motion**2),(GOLD,.025)]
        beat=int(s/.68)
        for n in range(max(0,beat-2),beat+1):
            age=s-n*.68
            center=[.5,.18,.82,.36,.68][(n+row)%5]
            radius=age*.62
            strength=clamp(1-age/1.28)
            edge=pulse(abs(x-center),radius,.032+age*.016)
            core=pulse(x,center,.065)*clamp(1-age*3)
            trail=pulse(abs(x-center),max(0,radius-.085),.048)
            layers.append((PALETTE[(n+row)%len(PALETTE)],strength*(.98*edge+.62*core+.28*trail)))
            layers.append((SILVER,.4*edge*strength))
        return blend(*layers)
    if p<.48:
        local=(s-duration*.23)*speed
        direction=1 if row%2==0 else -1
        wave=.5+.5*math.sin(2*math.pi*(x*3-direction*local*.9+row*.17))
        wave2=.5+.5*math.sin(2*math.pi*(x*5+direction*local*.58))
        return blend((hsv(x*1.45-direction*local*.19+row*.14),.14+.65*wave**2),
                     (SILVER,.23*wave2**8))
    if p<.74:
        local=(s-duration*.48)*speed
        layers=[((25,40,110),.11)]
        for n in range(6):
            direction=1 if (n+row)%2==0 else -1
            center=((local*(.48+n*.1)+n*.193+row*.1)%1.4)-.2
            if direction<0: center=1-center
            ahead=(center-x)*direction
            tail=math.exp(-max(0,ahead)*16) if ahead>=0 else 0
            head=pulse(x,center,.019)
            layers.append((PALETTE[(n+row)%len(PALETTE)],.64*tail+.7*head))
            layers.append((SILVER,.50*head))
        return blend(*layers)
    local=(s-duration*.74)*speed
    fade=clamp((1-p)/.04)
    # Gold/silver waves and localized bursts build toward the finale.
    wave=.14+.62*(.5+.5*math.sin(2*math.pi*(x*3.5-local*.95+row*.25)))**2
    wave2=(.5+.5*math.sin(2*math.pi*(x*7+local*.69-row*.19)))**9
    center=.5+.38*math.sin(local*.8+row*.7)
    ring=pulse(abs(x-center),(local*.48)%1.0,.035)
    return tuple(c*fade for c in blend((GOLD,wave), (SILVER,.78*wave2+.35*ring)))

def render(config,t):
    """Return one RGB byte buffer per enabled controller and its visual run data."""
    result=[]
    row=0
    scale=config["brightness"]/100
    tuning={**TUNING_DEFAULTS,**config}
    duration=config["duration"]
    camera_mode=tuning["white_style"]=="camera_drop"
    s=t-COUNTDOWN
    camera_intro=tuning["camera_intro_ms"]/1000
    local_opening=camera_mode and 0<=s<camera_intro
    club_drop=camera_mode and camera_intro<=s<duration*.23
    if camera_mode:
        white=later_camera_white(s,duration,tuning)
    elif tuning["white_style"]=="flashbulb":
        white=flashbulb_mix(t-COUNTDOWN,duration,tuning["white_interval_ms"],tuning["white_hold_ms"],tuning["white_tail_ms"],tuning["white_scope"])
    else:
        white=white_burst_mix(t-COUNTDOWN,duration,tuning["white_interval_ms"],tuning["white_hold_ms"],tuning["white_scope"])
    white*=clamp(tuning["white_bursts"]/100)
    energy=tuning["color_energy"]/100 if t>=COUNTDOWN else 1
    device_number=0
    for controller in config["controllers"]:
        if not controller["enabled"]: continue
        overlay=camera_overlay(s,controller,tuning,device_number) if local_opening else {}
        device_number+=1
        data=bytearray()
        runs=[]
        hidden=set(controller["hidden"])
        relays=set(controller.get("relay_pixels",[]))
        for run in controller["runs"]:
            start=len(data)//3
            indexes=positions(run["count"],run["reverse"])
            for i,x in enumerate(indexes):
                if start+i in relays:
                    # Verified binary outputs are control channels, not lights.
                    # ON stays full and constant, even when the visible strip fades.
                    data.extend((255,255,255))
                    continue
                if start+i in hidden:
                    color=(0,0,0)
                elif local_opening:
                    # Dim coloured background makes small camera flashes visible.
                    base=hsv(x*.18+.58+row*.11,.87,.16)
                    mix=overlay.get(start+i,0)*tuning["white_bursts"]/100
                    color=tuple(min(255,c*energy)*(1-mix)+255*mix for c in base)
                elif white>=1:
                    color=WHITE
                else:
                    base=club_color(s-camera_intro,x,row,tuning["motion_speed"],tuning["drop_bpm"]) if club_drop else color_at(t,duration,x,row,tuning["motion_speed"])
                    color=tuple(min(255,c*energy)*(1-white)+255*white for c in base)
                data.extend(int(max(0,min(255,v*scale))) for v in color)
            # Preview visually left-to-right, regardless of data transmission direction.
            raw=bytearray(data[start*3:])
            for index in relays:
                if start<=index<start+run["count"]:
                    offset=(index-start)*3
                    raw[offset:offset+3]=bytes(3)
            if run["reverse"]:
                raw=b"".join(raw[i:i+3] for i in range(len(raw)-3,-1,-3))
            runs.append({"name":run["name"],"count":run["count"],"rgb":bytes(raw).hex()})
            row+=1
        result.append((controller,bytes(data),runs))
    return result

def ddp_packets(data,seq=1):
    """Version 1, RGB24, display destination; final packet pushes the frame."""
    if len(data)%3: raise ValueError("RGB data must contain complete pixels")
    for offset in range(0,len(data),1440):
        chunk=data[offset:offset+1440]
        flags=0x40 | (1 if offset+len(chunk)==len(data) else 0)
        yield struct.pack("!BBBBIH",flags,seq,0x0B,1,offset,len(chunk))+chunk
        seq=seq%15+1

def send_frame(sock,data,ip,seq):
    for packet in ddp_packets(data,seq):
        sock.sendto(packet,(ip,4048))
        seq=seq%15+1
    return seq
