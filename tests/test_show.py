import copy
import http.client
import json
import os
import socket
import struct
import tempfile
import threading
import time
import urllib.request
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import app
import engine

class EngineTests(unittest.TestCase):
    def setUp(self):
        self.c=app.default_config()
        self.c["white_style"]="regular"

    def test_render_all_phases_and_exact_lengths(self):
        for t in (0,9.95,10,18,25,40,55,68,70):
            result=engine.render(self.c,t)
            self.assertEqual(len(result),1)
            _,data,runs=result[0]
            self.assertEqual(len(data),384*3)
            self.assertEqual([r["count"] for r in runs],[188,196])
            self.assertLessEqual(max(data),int(255*.35))
            self.assertEqual(len(bytes.fromhex(runs[0]["rgb"])),188*3)
        self.assertEqual(engine.render(self.c,70)[0][1],bytes(384*3))

    def test_white_bursts_sync_cap_hidden_and_disable(self):
        self.c["controllers"][0]["hidden"]=[67,258]
        self.c["controllers"][1]["enabled"]=True
        self.c["controllers"][1]["hidden"]=[3]
        white=bytes([int(255*.35)])*3
        for peak in engine.white_burst_times(self.c['duration']):
            for controller,data,runs in engine.render(self.c,engine.COUNTDOWN+peak+.08):
                for index in range(len(data)//3):
                    expected=bytes(3) if index in controller["hidden"] else white
                    self.assertEqual(data[index*3:index*3+3],expected)
        # In the gaps and when disabled, there is a real colour pattern, not white.
        for t in (engine.COUNTDOWN+.95,engine.COUNTDOWN+2.18):
            self.assertGreater(len(set(engine.render(self.c,t)[0][1])),5)
        self.c["white_bursts"]=0
        d=engine.render(self.c,engine.COUNTDOWN+.08)[0][1]
        self.assertGreater(len(set(d)),5)
        self.assertLessEqual(max(d),int(255*.35))

    def test_white_burst_spacing_and_fade(self):
        peaks=engine.white_burst_times(60)
        self.assertGreater(len(peaks),15)
        self.assertEqual(peaks[0],0)
        self.assertTrue(all(b-a>=1.25 for a,b in zip(peaks,peaks[1:])))
        self.assertEqual(engine.white_burst_mix(0),1)
        self.assertEqual(engine.white_burst_mix(-.01),0)
        self.assertGreater(engine.white_burst_mix(.4),0)
        self.assertLess(engine.white_burst_mix(.4),1)
        self.assertEqual(engine.white_burst_mix(.9),0)
        self.assertEqual(engine.white_burst_mix(30),0)
        self.assertEqual(engine.white_burst_mix(60*.96),0)
        for duration in (20,60,180):
            for interval in (1250,2500,5000):
                for hold in (100,250,400):
                    for scope in engine.WHITE_SCOPES:
                        peaks=engine.white_burst_times(duration,interval,hold,scope)
                        self.assertEqual(peaks[0],0)
                        self.assertTrue(all(b-a>=interval/1000-1e-9 for a,b in zip(peaks,peaks[1:])))
                        for peak in peaks:
                            self.assertLessEqual(peak+hold/1000+engine.WHITE_BURST_RELEASE,duration*.96+1e-9)
                            if scope=="opening":
                                self.assertLessEqual(peak+hold/1000+engine.WHITE_BURST_RELEASE,duration*.23+1e-9)
                            elif scope=="opening_finale":
                                self.assertTrue(peak+hold/1000+engine.WHITE_BURST_RELEASE<=duration*.23+1e-9 or peak-engine.WHITE_BURST_RISE>=duration*.74-1e-9)
                        self.assertEqual(engine.white_burst_mix(duration*.96,duration,interval,hold,scope),0)

    def test_tuning_changes_render(self):
        self.assertGreater(len(engine.white_burst_times(60,scope="throughout")),len(engine.white_burst_times(60)))
        self.assertGreater(len(engine.white_burst_times(60)),len(engine.white_burst_times(60,scope="opening")))
        self.assertGreater(len(engine.white_burst_times(60)),len(engine.white_burst_times(60,5000)))
        self.assertEqual(engine.white_burst_mix(.35,hold_ms=400),1)
        self.assertLess(engine.white_burst_mix(.35,hold_ms=100),1)
        self.c["white_scope"]="throughout"
        self.assertEqual(engine.render(self.c,40)[0][1],bytes([int(255*.35)])*(384*3))
        self.c["white_bursts"]=0
        self.c["motion_speed"]=50
        a=engine.render(self.c,30)[0][1]
        countdown=engine.render(self.c,5)[0][1]
        self.c["motion_speed"]=200
        self.assertNotEqual(engine.render(self.c,30)[0][1],a)
        self.assertEqual(engine.render(self.c,5)[0][1],countdown)
        self.c["color_energy"]=50
        a=engine.render(self.c,30)[0][1]
        self.c["color_energy"]=150
        b=engine.render(self.c,30)[0][1]
        self.assertGreater(sum(b),sum(a))
        self.assertLessEqual(max(b),int(255*.35))
        self.assertEqual(engine.render(self.c,70)[0][1],bytes(384*3))

    def test_hidden_and_reverse(self):
        self.c["controllers"][0]["hidden"]=[67,258]
        d=engine.render(self.c,13.3)[0][1]
        self.assertEqual(d[67*3:68*3],b"\x00"*3)
        self.assertEqual(d[258*3:259*3],b"\x00"*3)
        self.c["controllers"][0]["hidden"]=[]
        a=engine.render(self.c,27)[0][1][:188*3]
        self.c["controllers"][0]["runs"][0]["reverse"]=True
        b=engine.render(self.c,27)[0][1][:188*3]
        self.assertEqual(b,b"".join(a[i:i+3] for i in range(len(a)-3,-1,-3)))

    def test_packet_format_and_boundaries(self):
        data=bytes([12,34,56])*1001
        packets=list(engine.ddp_packets(data,14))
        self.assertEqual(len(packets),3)
        for index,p in enumerate(packets):
            flag,seq,typ,dest,offset,length=struct.unpack("!BBBBIH",p[:10])
            self.assertEqual(flag,0x41 if index==2 else 0x40)
            self.assertEqual(seq,[14,15,1][index])
            self.assertEqual((typ,dest,offset,length),(0x0B,1,index*1440,len(p)-10))
            self.assertLessEqual(len(p),1450)
        self.assertEqual(b"".join(p[10:] for p in packets),data)

    def test_udp_real_datagrams(self):
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as rx,socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as tx:
            rx.bind(("127.0.0.1",4048)); rx.settimeout(.5)
            data=bytes([40,80,120])*501
            self.assertEqual(engine.send_frame(tx,data,"127.0.0.1",15),2)
            self.assertEqual(b"".join(rx.recv(2048)[10:] for _ in range(2)),data)

class AppTests(unittest.TestCase):
    def setUp(self):
        self.c=app.default_config()
        self.c["controllers"][0]["ip"]="127.0.0.1"
        self.c["duration"]=20
        self.c["fps"]=10

    def test_validation(self):
        self.assertEqual(app.validate(self.c),self.c)
        for key,value in (("brightness",101),("fps",0),("duration",10),("timezone","Bogus/TZ")):
            c=copy.deepcopy(self.c);c[key]=value
            with self.assertRaises(ValueError):app.validate(c)
        c=copy.deepcopy(self.c)
        for key in engine.TUNING_DEFAULTS: del c[key]
        self.assertEqual(app.validate(c),self.c)
        for key,(low,high,_) in engine.TUNING_RANGES.items():
            for bad in (low-1,high+1,True,"100"):
                c=copy.deepcopy(self.c);c[key]=bad
                with self.assertRaises(ValueError):app.validate(c)
            for valid in (low,high):
                c=copy.deepcopy(self.c);c[key]=valid
                self.assertEqual(app.validate(c)[key],valid)
        for valid in engine.WHITE_SCOPES:
            c=copy.deepcopy(self.c);c["white_scope"]=valid
            self.assertEqual(app.validate(c)["white_scope"],valid)
        c=copy.deepcopy(self.c);c["white_scope"]="invalid"
        with self.assertRaises(ValueError):app.validate(c)
        c=copy.deepcopy(self.c);c["controllers"][0]["ip"]="8.8.8.8"
        with self.assertRaises(ValueError):app.validate(c)
        c=copy.deepcopy(self.c);c["controllers"][0]["ip"]=""
        with self.assertRaises(ValueError):app.require_targets(c)

    def test_discovery_network_limits(self):
        for address,expected in (("10.0.0.48/24","10.0.0.0/24"),
                                 ("192.168.5.0/28","192.168.5.0/28"),
                                 ("172.16.2.12/32","172.16.2.12/32")):
            self.assertEqual(str(app.discovery_network(address)),expected)
        for address in ("10.0.0.0/8","10.0.0.0/23","8.8.8.0/24",
                        "127.0.0.0/24","169.254.0.0/24","172.32.0.0/24",
                        "example.com","::1","10.0.0.1:80",None,{}):
            with self.subTest(address=address),self.assertRaises(ValueError):
                app.discovery_network(address)

    def test_wled_detection_and_rejection(self):
        info={"brand":"WLED","name":"Living room","ver":"0.15.0","leds":{"count":130},"live":True}
        with patch.object(app,"read_wled_info",return_value=info):
            self.assertEqual(app.probe_wled("10.0.0.15"),{"name":"Living room","version":"0.15.0","ip":"10.0.0.15","count":130,"live":True})
        fork={**info,"brand":"QuinLED","mac":"123456789abc","udpport":21324,"fxcount":100,"arch":"esp32"}
        with patch.object(app,"read_wled_info",return_value=fork):
            self.assertIsNotNone(app.probe_wled("10.0.0.15"))
        for bad in ({},[],{"name":"Other service","ver":"1","leds":{"count":2}},
                    {**info,"leds":{"count":True}},{**info,"leds":None},
                    {**info,"leds":{"count":0}},{**info,"ver":None}):
            with self.subTest(bad=bad),patch.object(app,"read_wled_info",return_value=bad):
                self.assertIsNone(app.probe_wled("10.0.0.15"))
        with patch.object(app,"read_wled_info",side_effect=TimeoutError):
            self.assertIsNone(app.probe_wled("10.0.0.15"))

    def test_discovery_real_http_read_only(self):
        requests=[]
        mode=["ok"]
        class FakeWLED(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                requests.append(self.path)
                if mode[0]=="redirect":
                    self.send_response(302); self.send_header("Location","/toggle"); self.end_headers(); return
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"brand":"WLED","name":"Digi-Quad","ver":"0.15.0","leds":{"count":639}}).encode())
        with ThreadingHTTPServer(("127.0.0.1",0),FakeWLED) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
            factory=http.client.HTTPConnection
            try:
                with patch.object(app.http.client,"HTTPConnection",side_effect=lambda host,port,timeout:factory("127.0.0.1",server.server_port,timeout=timeout)) as connect:
                    self.assertEqual(app.probe_wled("10.0.0.44")["count"],639)
                    connect.assert_called_with("10.0.0.44",80,timeout=app.SCAN_TIMEOUT)
                    mode[0]="redirect"
                    self.assertIsNone(app.probe_wled("10.0.0.44"))
                    self.assertEqual(requests,["/json/info","/json/info"])
            finally:
                server.shutdown(); thread.join()

    def test_scan_does_not_modify_config_and_is_bounded(self):
        initial=copy.deepcopy(self.c)
        def probe(ip):
            return {"ip":ip,"name":"WLED","count":20,"version":"0.15","live":False} if ip.endswith((".1",".6")) else None
        with patch.object(app,"probe_wled",side_effect=probe) as mock,patch.object(app,"SETTINGS",self.c,create=True),patch.dict(app.JOB,{"state":"idle"}):
            result=app.discover("10.0.0.0/29")
            self.assertEqual(result["scanned"],6)
            self.assertEqual(mock.call_count,6)
            self.assertEqual([d["ip"] for d in result["devices"]],["10.0.0.1","10.0.0.6"])
            self.assertEqual(self.c,initial)
            self.c["armed"]=True
            with self.assertRaises(ValueError): app.discover("10.0.0.0/29")
            self.c["armed"]=False
            with app.DISCOVERY_LOCK:
                with self.assertRaises(ValueError): app.discover("10.0.0.0/29")
                with self.assertRaises(ValueError): app.start(self.c,"test")
            self.assertEqual(mock.call_count,6)

    def test_87_pixel_controller_generates_color(self):
        self.c["white_style"]="flashbulb"
        self.c["controllers"][0]["enabled"]=False
        self.c["controllers"][1].update(name="Dig-Next-2",ip="127.0.0.1",enabled=True,
            runs=[{"name":"Living room","count":87,"reverse":False}])
        self.c["white_scope"]="throughout"
        self.c["white_bursts"]=0
        for t in (1,11,17,22,26,29):
            _,data,_=engine.render(self.c,t)[0]
            stats=app.frame_stats(data)
            self.assertEqual(len(data),261)
            self.assertEqual(stats["pixels"],87)
            self.assertGreater(stats["colored"],0)
            self.assertLessEqual(max(stats["peak_rgb"]),int(255*.35))
            packet=list(engine.ddp_packets(data))[0]
            self.assertEqual(len(packet),271)
            self.assertEqual(packet[10:],data)
        self.c["white_bursts"]=100
        self.assertEqual(app.frame_stats(engine.render(self.c,10)[0][1])["colored"],0)

    def test_diagnostic_status_reports_read_only_fields(self):
        payload={"info":{"ver":"0.15","leds":{"count":87,"fps":23,"rgbw":True,"pwr":100,"maxpwr":5000},
                         "live":True,"lm":"DDP","lip":"10.0.0.48","wifi":{"rssi":-62},"uptime":120},
                 "state":{"bri":45,"on":True,"lor":0}}
        with patch.object(app,"read_wled_info",return_value=payload) as read,patch.object(app,"log_event") as log:
            result=app.diagnostic_one(self.c["controllers"][0])
            read.assert_called_once_with("127.0.0.1",2.0,"/json/si")
            self.assertTrue(result["live"])
            self.assertEqual(result["brightness"],45)
            self.assertEqual(result["pixels"],87)
            self.assertEqual(result["live_override"],0)
            self.assertEqual(result["rssi"],-62)
            self.assertEqual(result["source_ip"],"10.0.0.48")
            log.assert_called_once_with("wled_status",**result)
        with patch.object(app,"read_wled_info",side_effect=TimeoutError),patch.object(app,"log_event"):
            self.assertFalse(app.diagnostic_one(self.c["controllers"][0])["reachable"])

    def setup_payloads(self,count=87):
        return {
            "/json/si":{"info":{"ver":"0.15.0","leds":{"count":count,"rgbw":True,"maxpwr":5000},"live":False,"wifi":{"rssi":-58}},"state":{"bri":128,"on":True,"lor":0}},
            "/json/cfg":{"if":{"live":{"en":True,"mso":False,"offset":0,"rlm":False,"timeout":25,"no-gc":False,"maxbri":False}},
                         "hw":{"led":{"total":count,"ins":[{"start":0,"len":count,"type":22,"pin":[2]}]}},
                         "nw":{"ins":[{"ssid":"PRIVATE_SSID","psk":"SECRET_VALUE"}]}}
        }

    def test_setup_check_pass_and_sensitive_fields_not_logged(self):
        d=self.c["controllers"][0];d["runs"]=[{"name":"Living room","count":87,"reverse":False}]
        payloads=self.setup_payloads()
        with patch.object(app,"read_wled_info",side_effect=lambda ip,timeout,path:payloads[path]) as read,patch.object(app,"log_event") as log:
            result=app.setup_check_one(d,{d["ip"]})
        self.assertEqual(result["status"],"pass")
        self.assertEqual(result["actual_pixels"],87)
        self.assertEqual(result["outputs"],[{"start":0,"end":86,"count":87,"type":22,"network":False}])
        self.assertEqual([call.args[2] for call in read.call_args_list],["/json/si","/json/cfg"])
        log.assert_called_once_with("controller_setup",**result)
        self.assertNotIn("SECRET_VALUE",json.dumps(result));self.assertNotIn("PRIVATE_SSID",json.dumps(result))
        self.assertNotIn("SECRET_VALUE",str(log.call_args))

    def test_setup_check_detects_configuration_issues_and_virtual_target(self):
        d=self.c["controllers"][0];d.update(name="Quad",ip="10.0.0.11",
            runs=[{"name":"Roof","count":509,"reverse":False},{"name":"Door","count":130,"reverse":False}])
        payloads=self.setup_payloads(639)
        info=payloads["/json/si"]["info"];info["live"]=True;info["wifi"]["rssi"]=-80
        payloads["/json/si"]["state"].update(bri=20,lor=2)
        config=payloads["/json/cfg"]
        config["if"]["live"].update(en=False,mso=True,offset=5,timeout=2)
        config["hw"]["led"]["ins"]=[{"start":0,"len":509,"type":22,"pin":[2]},{"start":509,"len":130,"type":80,"pin":[10,0,0,12]}]
        with patch.object(app,"read_wled_info",side_effect=lambda ip,timeout,path:payloads[path]),patch.object(app,"log_event"):
            result=app.setup_check_one(d,{"10.0.0.11","10.0.0.12"})
            self.assertEqual(result["status"],"error")
            self.assertEqual(result["outputs"][1]["target"],"10.0.0.12")
            alerts={f["label"]:f["level"] for f in result["checks"]}
            for label in ("Existing realtime stream","Receive UDP realtime","Main segment only","Realtime LED offset","Realtime timeout","Wi-Fi signal","WLED brightness","Duplicate network target"):
                self.assertEqual(alerts[label],"warning",label)
            self.assertEqual(alerts["Realtime override"],"error")
            result=app.setup_check_one(d,{"10.0.0.11"})
            self.assertFalse(any(f["label"]=="Duplicate network target" for f in result["checks"]))

    def test_setup_check_unavailable_config_and_count_mismatch(self):
        d=self.c["controllers"][0];d["runs"]=[{"name":"Living room","count":87,"reverse":False}]
        payloads=self.setup_payloads()
        def read(ip,timeout,path):
            if path=="/json/cfg": raise ValueError("Access unavailable")
            return payloads[path]
        with patch.object(app,"read_wled_info",side_effect=read),patch.object(app,"log_event"):
            result=app.setup_check_one(d,{d["ip"]})
            self.assertEqual(result["status"],"review")
            self.assertTrue(any(f["level"]=="unknown" for f in result["checks"]))
            payloads["/json/si"]["info"]["leds"]["count"]=90
            self.assertEqual(app.setup_check_one(d,{d["ip"]})["status"],"error")
        with patch.object(app,"read_wled_info",side_effect=TimeoutError),patch.object(app,"log_event"):
            self.assertEqual(app.setup_check_one(d,{d["ip"]})["status"],"error")

    def test_setup_check_includes_disabled_without_writing_config(self):
        self.c["controllers"][0]["runs"]=[{"name":"Living room","count":87,"reverse":False}]
        initial=copy.deepcopy(self.c)
        payloads=self.setup_payloads()
        with patch.object(app,"read_wled_info",side_effect=lambda ip,timeout,path:payloads[path]) as read,patch.object(app,"log_event"):
            result=app.setup_checks(self.c)
        self.assertEqual(self.c,initial)
        self.assertEqual([d["status"] for d in result],["pass","skipped"])
        self.assertEqual(read.call_count,2)
        self.assertFalse(app.DIAGNOSTIC_LOCK.locked())

    def test_handbook_ui_serves_local_fonts(self):
        with ThreadingHTTPServer(("127.0.0.1",0),app.Handler) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f"http://127.0.0.1:{server.server_port}"
            try:
                with urllib.request.urlopen(base,timeout=2) as r:
                    html=r.read().decode()
                for section in ("preview","live","settings","controllers"):
                    self.assertIn(f'href="#{section}"',html);self.assertIn(f'id="{section}"',html)
                with urllib.request.urlopen(base+"/style.css",timeout=2) as r:
                    css=r.read().decode()
                for filename in ("handbook-display.ttf","handbook-regular.ttf","handbook-bold.ttf"):
                    route="/fonts/"+filename
                    self.assertIn(route,css)
                    with urllib.request.urlopen(base+route,timeout=2) as r:
                        self.assertEqual(r.headers.get_content_type(),"font/ttf")
                        self.assertEqual(r.read(),(app.ROOT/"static/fonts"/filename).read_bytes())
                for filename in ("OFL-Cormorant-Garamond.txt","OFL-Lora.txt"):
                    self.assertTrue((app.ROOT/"static/fonts"/filename).exists())
            finally:
                server.shutdown();thread.join()

    def test_fast_white_flashes_stay_separate_and_inside_show(self):
        for duration in (20,60,180):
            for hold in (100,250,400):
                for scope in engine.WHITE_SCOPES:
                    peaks=engine.white_burst_times(duration,750,hold,scope)
                    release=engine.white_burst_release(750,hold)
                    self.assertTrue(all(b-a>=.75-1e-9 for a,b in zip(peaks,peaks[1:])))
                    self.assertLessEqual(hold/1000+release+engine.WHITE_BURST_RISE,.75-.08+1e-9)
                    for peak in peaks:
                        self.assertLessEqual(peak+hold/1000+release,duration*.96+1e-9)
                        self.assertEqual(engine.white_burst_mix(peak,duration,750,hold,scope),1)
                    self.assertEqual(engine.white_burst_mix(duration*.96,duration,750,hold,scope),0)
        self.assertGreater(len(engine.white_burst_times(60,750,100,"throughout")),
                           len(engine.white_burst_times(60,1250,100,"throughout")))

    def relay_config(self):
        c=copy.deepcopy(self.c)
        c["controllers"][0].update(name="Dig-Next-2",runs=[{"name":"Living room","count":87,"reverse":False}],relay_pixels=[86])
        return c

    def relay_payload(self):
        payloads=self.setup_payloads(87)
        cfg=payloads["/json/cfg"]
        cfg["hw"]["led"]["ins"]=[{"start":0,"len":86,"type":30,"pin":[2]},{"start":86,"len":1,"type":40,"pin":[5]}]
        cfg["if"]["live"]["dmx"]={"addr":1}
        return payloads

    def test_retired_relay_settings_are_ignored(self):
        c=self.relay_config()
        c["controllers"][0]["relay_pixels"]=[86,999]
        c["controllers"][0]["hidden"]=[86]
        normalized=app.validate(c)
        self.assertNotIn("relay_pixels",normalized["controllers"][0])
        self.assertEqual(normalized["controllers"][0]["hidden"],[86])
        self.assertEqual(normalized["controllers"][0]["runs"][0]["count"],87)

    def test_non_light_output_omitted_without_relay_checks(self):
        c=app.validate(self.relay_config());d=c["controllers"][0]
        payload=self.relay_payload()
        payload["/json/cfg"]["if"]["live"]["rlm"]=True
        payload["/json/si"]["state"]["on"]=False
        payload["/json/si"]["info"]["maps"]=[]
        for mapping in (True,False):
            payload["/json/cfg"]["if"]["live"]["rlm"]=mapping
            with patch.object(app,"read_wled_info",side_effect=lambda ip,to,path:payload[path]):
                result=app.check_one(d)
                self.assertTrue(result["ok"],result["message"])
                self.assertEqual(result["excluded_pixels"],[86])
            with patch.object(app,"read_wled_info",side_effect=lambda ip,to,path:payload[path]),patch.object(app,"log_event"):
                checked=app.setup_check_one(d,{d["ip"]})
                self.assertNotEqual(checked["status"],"error")
                self.assertTrue(checked["outputs"][-1]["binary"])
        # No config response must not create a relay-specific block.
        with patch.object(app,"read_wled_info",side_effect=lambda ip,to,path:payload["/json/si"] if path=="/json/si" else {}):
            self.assertTrue(app.check_one(d)["ok"])

    def test_automatic_exclusion_respects_reported_led_map(self):
        c=app.validate(self.relay_config());d=c["controllers"][0]
        payload=self.relay_payload()
        payload["/json/si"]["info"]["maps"]=[{"id":0}]
        payload["/json/si"]["state"]["ledmap"]=0
        payload["/json/cfg"]["if"]["live"]["rlm"]=True
        mapping=list(range(87));mapping[4],mapping[86]=mapping[86],mapping[4]
        payload["/ledmap.json"]={"map":mapping}
        with patch.object(app,"read_wled_info",side_effect=lambda ip,to,path:payload[path]):
            result=app.check_one(d)
        self.assertTrue(result["ok"])
        self.assertIn(4,result["excluded_pixels"])

    def test_sparse_ddp_never_writes_non_light_channels(self):
        data=bytes([120,40,80])*87
        only=list(engine.ddp_packets(data,1,[86]))
        self.assertEqual(len(only),1)
        self.assertEqual(struct.unpack("!BBBBIH",only[0][:10]),(0x41,1,0x0B,1,0,258))
        self.assertEqual(len(only[0][10:]),258)
        packets=list(engine.ddp_packets(data,14,[4,86]))
        self.assertEqual(len(packets),2)
        self.assertEqual(struct.unpack("!BBBBIH",packets[0][:10]),(0x40,14,0x0B,1,0,12))
        self.assertEqual(struct.unpack("!BBBBIH",packets[1][:10]),(0x41,15,0x0B,1,15,243))
        self.assertEqual(list(engine.ddp_packets(bytes(3),1,[0])),[])

    def test_worker_automatically_omits_non_light_output(self):
        c=app.validate(self.relay_config())
        d=c["controllers"][0]
        payload=self.relay_payload()
        app.STOP.clear()
        sent=[]
        def send(sock,data,ip,seq,excluded):
            sent.extend(engine.ddp_packets(data,seq,excluded))
            app.STOP.set()
            return seq+len(sent)
        with patch.object(app,"read_wled_info",side_effect=lambda ip,to,path:payload[path]),patch.object(app,"send_frame",side_effect=send),patch.object(app,"log_event"):
            app.worker(c,"test")
        self.assertEqual(len(sent),1)
        self.assertEqual(len(sent[0]),10+258)
        self.assertEqual(app.JOB["state"],"stopped")
        app.STOP.clear()

    def test_flashbulb_rhythm_and_bounded_envelopes(self):
        for duration in (20,60,180):
            for interval in (750,1250,5000):
                for hold in (100,250,400):
                    for scope in engine.WHITE_SCOPES:
                        events=engine.flashbulb_events(duration,interval,hold,550,scope)
                        self.assertEqual(events[0][0],0)
                        for i,(peak,h,tail) in enumerate(events):
                            self.assertGreater(tail,0)
                            self.assertEqual(engine.flashbulb_mix(peak,duration,interval,hold,550,scope),1)
                            self.assertLessEqual(peak+h+tail,duration*.96+1e-9)
                            if i+1<len(events):
                                self.assertGreaterEqual(events[i+1][0]-peak,interval/1000-1e-9)
                                self.assertLessEqual(peak+h+tail+.035,events[i+1][0]+1e-9)
                            if scope=="opening":
                                self.assertLessEqual(peak+h+tail,duration*.23+1e-9)
                        self.assertEqual(engine.flashbulb_mix(duration*.96,duration,interval,hold,550,scope),0)
        events=engine.flashbulb_events(60,750,100,550,"throughout")
        self.assertEqual([round(e[0],3) for e in events[:4]],[0,.75,1.5,2.438])
        self.assertGreater(events[3][2],events[0][2])
        self.assertGreater(events[4][0]-events[3][0],events[1][0]-events[0][0])
        self.assertLess(engine.flashbulb_mix(.15,60,750,100,550,"throughout"),1)

    def test_cue_timeline_and_center_out(self):
        c=app.validate(self.relay_config())
        c["controllers"][0]["_excluded_pixels"]=[86]
        self.assertEqual(engine.lead_seconds(c),60)
        self.assertEqual(engine.show_time(c,0),-50)
        self.assertEqual(engine.show_time(c,50),0)
        self.assertEqual(engine.show_time(c,60),10)
        self.assertEqual(engine.phase(engine.show_time(c,0),20),"One-minute warning")
        self.assertEqual(engine.phase(engine.show_time(c,6),20),"Get ready")
        self.assertEqual(engine.phase(engine.show_time(c,50),20),"Countdown")
        self.assertEqual(engine.phase(engine.show_time(c,60),20),"Midnight fireworks")
        self.assertGreater(sum(engine.cue_color(-50,.5)),sum(engine.cue_color(-50,0)))
        self.assertEqual(engine.cue_color(-49.1,.15),engine.cue_color(-49.1,.85))
        self.assertGreater(sum(engine.cue_color(-49,.12)),sum(engine.cue_color(-49,.5)))
        self.assertEqual(engine.cue_color(-43,.1),engine.cue_color(-1,.9))
        for elapsed in (0,1,5.99,6,49.99,50,59.99,60,60.75,79.99):
            _,data,_=engine.render(c,engine.show_time(c,elapsed))[0]
            self.assertEqual(data[-3:],bytes(3))
            self.assertLessEqual(max(data[:-3]),int(255*.35))
        c["cue_enabled"]=False
        self.assertEqual(engine.lead_seconds(c),10)
        self.assertEqual(engine.show_time(c,10),10)

    def test_local_camera_bursts_are_small_unique_and_spatial(self):
        # Cover the Dig-Next 2, the complete roofline and a tiny strip.
        for lengths,excluded in (((87,),(86,)),((188,125,196,130),(67,258,275)),((5,),())):
            events=engine.camera_events(lengths,excluded,65,2000,11,0)
            visible=sum(lengths)-len(excluded)
            self.assertEqual(len(events),min(13,visible))
            used=set()
            for start,center,lo,hi in events:
                self.assertLess(start,2)
                self.assertLessEqual(lo,center)
                self.assertLessEqual(center,hi)
                self.assertNotIn(center,excluded)
                self.assertLessEqual(hi-lo+1,min(11,max(1,int(visible*.09))))
                self.assertFalse(used.intersection(range(lo,hi+1)))
                self.assertTrue(any(a<=lo<=hi<a+n for a,n in zip([sum(lengths[:i]) for i in range(len(lengths))],lengths)))
                used.update(range(lo,hi+1))
            if visible>=13:
                self.assertAlmostEqual(events[1][0]-events[0][0],1/6.5)
                self.assertEqual(len(events),13)

    def test_camera_pop_spreads_and_fades_and_binary_is_omitted(self):
        c=app.validate(self.relay_config())
        c["controllers"][0]["_excluded_pixels"]=[86]
        c.update(white_style="camera_drop",white_bursts=100,camera_rate=65,camera_intro_ms=2000,camera_spread=11,camera_tail_ms=275)
        d=c["controllers"][0]
        start=engine.camera_overlay(0,d,c,0)
        expanding=engine.camera_overlay(.09,d,c,0)
        self.assertEqual(len(start),1)
        self.assertGreater(len(expanding),len(start))
        self.assertLess(max(expanding.values()),max(start.values()))
        self.assertFalse(engine.camera_overlay(2,d,c,0))
        cap=int(255*c["brightness"]/100)
        for frame in range(80):
            t=frame/40
            overlay=engine.camera_overlay(t,d,c,0)
            self.assertNotIn(86,overlay)
            self.assertLessEqual(len(overlay),3*7)
            _,data,_=engine.render(c,10+t)[0]
            self.assertEqual(data[-3:],bytes(3))
            self.assertLessEqual(max(data[:-3]),cap)
            # Never send the whole living-room strip full white at the rapid local rate.
            white=sum(data[i:i+3]==bytes([cap]*3) for i in range(0,258,3))
            self.assertLessEqual(white,7)
        c["white_bursts"]=0
        self.assertEqual(engine.camera_overlay(0,d,c,0),{})
        self.assertNotIn(bytes([cap]*3),[engine.render(c,10)[0][1][i:i+3] for i in range(0,258,3)])

    def test_club_drop_starts_after_intro_and_preserves_brightness(self):
        c=app.validate(self.relay_config())
        c["controllers"][0]["_excluded_pixels"]=[86]
        c["white_style"]="camera_drop"
        c["white_scope"]="throughout"
        c["duration"]=60
        self.assertEqual(engine.phase(10,60,c),"Camera flashbulbs")
        self.assertEqual(engine.phase(11.99,60,c),"Camera flashbulbs")
        self.assertEqual(engine.phase(12,60,c),"Club drop")
        self.assertEqual(engine.phase(25,60,c),"Prismatic chase")
        self.assertEqual(engine.later_camera_white(2.5,60,c),0)
        cap=int(255*c["brightness"]/100)
        frames=[]
        for t in (12,12.1,12.2,12.5,13,15,18):
            data=engine.render(c,t)[0][1]
            self.assertEqual(data[-3:],bytes(3))
            self.assertLessEqual(max(data[:-3]),cap)
            colors=[data[i:i+3] for i in range(0,258,3)]
            self.assertGreater(sum(max(v)!=min(v) for v in colors),70)
            self.assertTrue(all(any(v) for v in colors))
            frames.append(data)
        self.assertEqual(len(set(frames)),len(frames))
        c["drop_bpm"]=100
        a=engine.render(c,13)[0][1]
        c["drop_bpm"]=150
        self.assertNotEqual(a,engine.render(c,13)[0][1])

    def test_camera_style_migration_and_legacy_styles(self):
        c=copy.deepcopy(self.c)
        for key in ("camera_rate","camera_intro_ms","camera_spread","camera_tail_ms","drop_bpm"):
            del c[key]
        c["white_style"]="flashbulb"
        updated=app.validate(c)
        self.assertEqual(updated["white_style"],"camera_drop")
        self.assertEqual(updated["camera_rate"],65)
        c["white_style"]="regular"
        self.assertEqual(app.validate(c)["white_style"],"regular")
        updated["white_style"]="flashbulb"
        self.assertEqual(app.validate(updated)["white_style"],"flashbulb")

    def test_cue_and_flashbulb_settings_validation(self):
        c=copy.deepcopy(self.c)
        self.assertEqual(app.validate(c)["white_style"],"camera_drop")
        self.assertTrue(app.validate(c)["cue_enabled"])
        for key,value in (("white_style","invalid"),("cue_enabled",1),("white_tail_ms",1001)):
            bad={**c,key:value}
            with self.assertRaises(ValueError):app.validate(bad)
        self.assertFalse(app.validate({**c,"cue_enabled":False})["cue_enabled"])

    def test_full_preview_and_removed_relay_test(self):
        c=self.relay_config()
        c["cue_enabled"]=True
        with patch.object(app,"SETTINGS",app.validate(c),create=True),patch.object(app,"send_frame") as send:
            with ThreadingHTTPServer(("127.0.0.1",0),app.Handler) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                base=f"http://127.0.0.1:{server.server_port}"
                try:
                    for t,phase in ((0,"One-minute warning"),(6,"Get ready"),(50,"Countdown"),(60,"Camera flashbulbs"),(62,"Club drop"),(80,"Complete")):
                        with urllib.request.urlopen(f"{base}/api/preview?full=1&t={t}") as response:
                            result=json.load(response)
                        self.assertEqual(result["phase"],phase)
                    with urllib.request.urlopen(base+"/api/preview?t=10") as response:
                        self.assertEqual(json.load(response)["phase"],"Camera flashbulbs")
                    req=urllib.request.Request(base+"/api/relay-test",data=b"{}",headers={"Content-Type":"application/json"})
                    with self.assertRaises(urllib.error.HTTPError) as rejected:
                        urllib.request.urlopen(req)
                    self.assertEqual(rejected.exception.code,410)
                finally:
                    server.shutdown();thread.join()
            send.assert_not_called()

    def test_scheduler_starts_at_one_minute_before_target(self):
        c=copy.deepcopy(self.c)
        c["armed"]=True
        c["cue_enabled"]=True
        target=app.target_epoch(c)
        with patch.object(app,"SETTINGS",c,create=True),patch.object(app,"save_config"),patch.object(app,"is_busy",return_value=False),patch.object(app,"start") as start,patch.object(app.time,"time",return_value=target-68),patch.object(app.time,"sleep",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                app.scheduler()
            start.assert_called_once()
            settings,source,first=start.call_args.args
            self.assertFalse(settings["armed"])
            self.assertEqual(source,"schedule")
            self.assertEqual(first,target-60)
        # At the scheduled stream start, the worker emits the T-60 cue.
        app.STOP.clear()
        seen=[]
        def fake_render(config,t):
            seen.append(t)
            app.STOP.set()
            return []
        with patch.object(app,"connections",return_value=[{"ok":True}]),patch.object(app,"render",side_effect=fake_render),patch.object(app,"log_event"):
            app.worker(c,"schedule",time.time()+.08)
        self.assertAlmostEqual(seen[0],-50,delta=.10)
        app.STOP.clear()

    def test_target_timezone(self):
        self.c["target"]="2027-01-01T00:00"
        self.assertEqual(app.target_epoch(self.c),1798786800) # 2027-01-01 07:00 UTC (BC permanent daylight time)

    def test_settings_persistence(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,"CONFIG",Path(tmp)/"config.json"):
            self.c["armed"]=True
            app.save_config(self.c)
            self.assertEqual(app.load_config(),self.c)

    def test_worker_sends_and_stops(self):
        calls=[]
        app.STOP.clear()
        def fake_send(sock,data,ip,seq):
            calls.append((ip,len(data)))
            app.STOP.set()
            return seq
        with patch.object(app,"connections",return_value=[{"ok":True}]),patch.object(app,"send_frame",side_effect=fake_send),patch.object(app,"log_event") as log:
            app.worker(self.c,"test")
        frame=next(c.kwargs for c in log.call_args_list if c.args[0]=="ddp_frame")
        self.assertEqual(frame["frames_sent"],1)
        self.assertEqual(frame["colored_frames_sent"],1)
        self.assertEqual(frame["pixels"],384)
        self.assertEqual(frame["datagrams_sent"],1)
        self.assertGreater(frame["colored"],0)
        self.assertEqual(calls,[("127.0.0.1",1152)])
        self.assertEqual(app.JOB["state"],"stopped")
        app.STOP.clear()

    def test_worker_blocks_invalid_connection(self):
        app.STOP.clear()
        with patch.object(app,"connections",return_value=[{"name":"Digi-Quad","ok":False,"message":"Count mismatch"}]),patch.object(app,"send_frame") as send:
            app.worker(self.c,"test")
            send.assert_not_called()
        self.assertEqual(app.JOB["state"],"error")

    def test_scheduled_alignment(self):
        self.c["cue_enabled"]=False
        app.STOP.clear()
        seen=[]
        start=time.time()+.12
        def fake_render(c,elapsed):
            seen.append(elapsed)
            app.STOP.set()
            return []
        with patch.object(app,"connections",return_value=[{"ok":True}]),patch.object(app,"render",side_effect=fake_render):
            app.worker(self.c,"schedule",start)
        self.assertGreaterEqual(time.time(),start)
        self.assertLess(seen[0],.1)
        app.STOP.clear()

if __name__=="__main__":
    unittest.main()
