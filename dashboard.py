"""Session-local resource history and a shared dashboard layout."""
from collections import deque
import math
import time
from i18n import tr

# Only requested while a dashboard is open. Never include process arguments.
DETAIL = r"""
echo "os $(uname -srm)"
case "$(uname -s)" in
Linux)
    awk '/^cpu[0-9]+ / {if (++n<=128) printf "core %s %.0f %.0f\n",substr($1,4),$2+$3+$4+$5+$6+$7+$8+$9,$5+$6}
         END {print "cores",n}' /proc/stat
    awk '/^SwapTotal:/ {s=$2} /^SwapFree:/ {print "swap",s-$2,s}' /proc/meminfo
    awk '{print "uptime",$1}' /proc/uptime
    awk '{print "load",$1,$2,$3}' /proc/loadavg
    awk 'NR>2 && $1!="lo:" {r+=$2;t+=$10} END {printf "net %.0f %.0f\n",r,t}' /proc/net/dev
    awk '$3 ~ /^(sd[a-z]+|hd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+)$/ {
         r+=$6;w+=$10;n++} END {if(n) printf "io %.0f %.0f\n",r*512,w*512}' /proc/diskstats
    ;;
Darwin)
    echo "cores $(sysctl -n hw.logicalcpu)"
    sysctl -n vm.loadavg | awk '{print "load",$2,$3,$4}'
    sysctl -n kern.boottime | awk -v now="$(date +%s)" '{print "uptime",now-int($4)}'
    netstat -ibn | awk '$3 ~ /^<Link/ && $1 !~ /^lo/ {r+=$7;t+=$10;n++}
        END {if(n) printf "net %.0f %.0f\n",r,t}'
    ;;
esac
df -lkP | awk '($1 ~ /^\/dev\// || $6=="/") && $2>0 && $6 !~ /^\/snap\// && !seen[$1]++ {
    print "fs",$3,$2,substr($6,1,64)}' | head -24
ps -A -o pid= -o pcpu= -o rss= -o comm= | awk 'NF>=4 {
    sub(/^.*\//,"",$4); print $1,$2,$3,substr($4,1,48)}' |
    (data=$(cat); for k in 2 3; do printf "%s\n" "$data" | sort -k"$k","$k"nr | head -10 | sed "s/^/proc /"; done)
"""


def numbers(parts):
    values = tuple(float(p) for p in parts)
    if any(not 0 <= n < 1e25 for n in values):
        raise ValueError
    return values


class Metrics:
    def __init__(self):
        self.previous = {}

    def snapshot(self, output, values):
        now = time.monotonic()
        sample = dict(values, stamp=now, clock=time.strftime("%H:%M:%S"), processes={}, volumes=[], core={})
        counters = {}
        for line in output.decode("utf8", "replace").splitlines():
            parts = line.split()
            if not parts:
                continue
            key, args = parts[0], parts[1:]
            try:
                if key == "os":
                    sample[key] = " ".join(args)[:48]
                elif key in ("ram", "disk", "swap"):
                    used, total = numbers(args)
                    if total and used <= total:
                        sample[key+"_size"] = (used*1024, total*1024)
                elif key == "load" and len(args) == 3:
                    sample[key] = "   ".join(f"{n:.2f}" for n in numbers(args))
                elif key in ("cores", "uptime"):
                    n, = numbers(args)
                    sample[key] = int(n)
                elif key == "fs" and len(args) == 3:
                    used, total = numbers(args[:2])
                    if total:
                        sample["volumes"].append((args[2][:32], used*1024, total*1024))
                elif key == "proc" and len(args) == 4:
                    pid, cpu, rss = numbers(args[:3])
                    sample["processes"][int(pid)] = (cpu, rss*1024, args[3][:32])
                elif key in ("core", "net", "io"):
                    name = key if key != "core" else "cpu"+str(int(args.pop(0)))
                    a, b = numbers(args)
                    counters[name] = now, a, b
                    if name not in self.previous:
                        continue
                    old, x, y = self.previous[name]
                    elapsed = now-old
                    if not 0 < elapsed < 12 or a < x or b < y:
                        continue
                    if key == "core":
                        if a > x and b-y <= a-x:
                            sample["core"][int(name[3:])] = 100*(1-(b-y)/(a-x))
                    else:
                        sample[key+"0"], sample[key+"1"] = (a-x)/elapsed, (b-y)/elapsed
            except (ValueError, IndexError, OverflowError):
                continue
        self.previous = counters
        return sample


def size(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if n < 1024 or unit == "PiB":
            return f"{n:.1f} {unit}"
        n /= 1024


def title():
    return tr("서버 대시보드")


class Dashboard:
    def __init__(self, host):
        self.host = host
        self.samples = deque(maxlen=330)
        self.popup = None
        self.span = 60
        self.frozen = None
        self.sort = 0

    def update(self, sample):
        # Keep only the graph series in past samples, not process names or paths.
        if self.samples:
            self.samples[-1] = {k:v for k,v in self.samples[-1].items()
                                if k in ("stamp", "cpu", "ram", "disk", "net0", "net1", "io0", "io1")}
        self.samples.append(sample)
        if self.popup and not self.frozen:
            self.popup.refresh()

    def stop(self):
        self.samples.clear()
        self.frozen = None
        if self.popup:
            self.popup.close()

    def controls(self):
        return [("1 min", 60), ("5 min", 300), ("15 min", 900),
                (tr("계속") if self.frozen else tr("일시 정지"), "pause"),
                (tr("정렬") + (" · CPU ↓" if self.sort == 0 else " · RAM ↓"), "sort")]

    def select(self, action):
        if action == "pause":
            self.frozen = None if self.frozen else list(self.samples)
        elif action == "sort":
            self.sort = 1-self.sort
        else:
            self.span = action
        self.popup.refresh()

    def draw(self, g, t, w):
        rows = self.frozen or list(self.samples)
        s = rows[-1] if rows else {"stamp":time.monotonic()}
        end = s["stamp"]
        rows = [r for r in rows if r["stamp"] >= end-self.span]
        teal = "#52d7b7" if t.dark else "#098476"
        violet = "#c4a6ff" if t.dark else "#8156b3"
        amber = "#ffc076" if t.dark else "#ba5c18"
        text, rect, line = g.text, g.rect, g.line
        def card(x,y,width,height):
            rect(x,y,width,height,t.panel,13)
        def bar(x,y,width,value,color):
            rect(x,y,width,6,t.tint,3)
            if value > 0:
                rect(x,y,max(3,width*min(value/100,1)),6,color,3)
        def plot(x,y,width,height,keys,colors,limit):
            for n in range(3):
                yy = y+height*n/2
                line([(x,yy),(x+width,yy)],t.line,1)
            for key,color in zip(keys,colors):
                points = []
                last = None
                def stroke():
                    if len(points)>1:
                        line(points,color,2)
                    if points:
                        px,py=points[-1]
                        rect(px-3,py-3,6,6,color,3)
                for row in rows:
                    current = row["stamp"]
                    if key not in row or (last and current-last>8):
                        stroke()
                        points = []
                    if key in row:
                        points.append((x+width*(1-(end-current)/self.span),
                                       y+height*(1-min(row[key]/limit,1))))
                    last = current
                stroke()
        rect(0,0,w,862,t.page)
        live = any(k in s for k in ("cpu","ram","disk","cores","load"))
        status = tr("일시 정지") if self.frozen else (tr("실시간") if live else tr("데이터 대기 중"))
        text(22,22,self.host[:28],21,t.ink,True)
        text(w-22,22,status+"   ·   "+s.get("clock","—"),13,teal if live else t.muted,True,True)
        uptime = s.get("uptime")
        up = f"{uptime//86400}d  {uptime//3600%24:02}:{uptime//60%60:02}" if uptime is not None else "—"
        text(22,50,s.get("os","—")[:33]+"    ·    "+tr("가동 시간")+"  "+up,13,t.muted)
        text(w-22,50,"Load  1 / 5 / 15m     "+s.get("load","—"),13,t.muted,False,True)
        width = (w-64)/3
        for i,(k,c) in enumerate(zip(("cpu","ram","disk"),(t.accent,teal,violet))):
            x = 18+i*(width+14)
            card(x,73,width,171)
            text(x+16,95,k.upper(),14,c,True)
            text(x+width-16,102,f"{s[k]:.1f}%" if k in s else "—",25,t.ink,True,True)
            desc = (tr("논리 CPU {0}개",s.get("cores","—")) if not i
                    else " / ".join(map(size,s.get(k+"_size",()))) or "—")
            text(x+16,130,desc,12,t.muted)
            plot(x+16,151,width-32,56,[k],[c],100)
            text(x+16,226,f"−{self.span//60} min",11,t.muted)
            text(x+width-16,226,"0 – 100%",11,t.muted,False,True)
        half = (w-50)/2
        for i,(key,name,labels) in enumerate([("net",tr("네트워크"),("↓ RX","↑ TX")),("io",tr("디스크 입출력"),("READ","WRITE"))]):
            x = 18+i*(half+14)
            card(x,258,half,136)
            keys = (key+"0",key+"1")
            limit = max([1]+[r.get(k,0) for k in keys for r in rows])
            text(x+16,280,name,15,t.ink,True)
            text(x+half-16,280,"0 – "+size(limit)+"/s" if any(k in r for k in keys for r in rows) else "—",12,t.muted,False,True)
            for j,k in enumerate(keys):
                text(x+16+j*(half/2),305,labels[j]+"   "+(size(s[k])+"/s" if k in s else "—"),13,(t.accent,amber)[j],True)
            plot(x+16,324,half-32,54,keys,[t.accent,amber],limit)
        card(18,408,w-36,104)
        text(34,431,tr("코어별 사용률"),14,t.ink,True)
        text(w-34,431,"SWAP    "+(" / ".join(map(size,s.get("swap_size",()))) or "—"),12,t.muted,False,True)
        cores = sorted(s.get("core",{}).items())
        if not cores:
            text(34,472,"—",13,t.muted)
        cols = max(1, min(16,len(cores))) if len(cores)<=32 else math.ceil(len(cores)/2)
        cell = (w-64)/cols
        for i,(num,v) in enumerate(cores):
            x,y = 34+(i%cols)*cell,456+(i//cols)*26
            if cell>=47:
                text(x,y,f"{num}·{v:.0f}%",11,t.muted)
            bar(x,y+9,cell-6,v,amber if v>=85 else t.accent)
        left = (w-50)*.56
        card(18,526,left,316)
        text(34,550,tr("프로세스")+"   ·   TOP 10",15,t.ink,True)
        text(left+2,550,"CPU ↓" if not self.sort else "RAM ↓",12,t.accent,True,True)
        for a,b in ((34,"PID"),(112,tr("이름")),(left-180,"CPU"),(left-83,"RSS")):
            text(a,580,b,12,t.muted,True)
        procs = sorted(s.get("processes",{}).items(),key=lambda item:item[1][self.sort],reverse=True)
        for i,(pid,(cpu,rss,name)) in enumerate(procs[:10]):
            y=605+i*24
            text(34,y,str(pid),12,t.muted)
            text(112,y,name[:max(8,int((left-306)/12))],13,t.ink)
            text(left-180,y,f"{cpu:.1f}%",13,t.accent,True)
            text(left-83,y,size(rss),12,t.ink)
        x=left+32
        card(x,526,w-x-18,316)
        text(x+16,550,tr("파일 시스템"),15,t.ink,True)
        volumes=sorted(s.get("volumes",[]),key=lambda v:v[1]/v[2],reverse=True)
        for i,(mount,used,total) in enumerate(volumes[:6]):
            y=583+i*43
            value=used/total*100
            text(x+16,y,mount[:13],12,t.ink,True)
            text(w-34,y,f"{size(used)} / {size(total)}   {value:.0f}%",12,t.muted,False,True)
            bar(x+16,y+13,w-x-50,value,amber if value>=85 else teal)
        if not volumes:
            text(x+16,590,"—",14,t.muted)
        if not procs:
            text(34,605,"—",14,t.muted)

