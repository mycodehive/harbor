"""Read host-wide usage on a separate, non-interactive SSH channel."""
import dashboard
import math
import shlex
import subprocess
import threading
import time

# Only fixed commands go to the remote shell. No host fields or user input.
_SCRIPT = r"""
export LC_ALL=C
case "$(uname -s)" in
Linux)
    awk 'NR==1 && $1=="cpu" {
        printf "ticks %.0f %.0f\n",$2+$3+$4+$5+$6+$7+$8+$9,$5+$6
    }' /proc/stat
    awk '/^MemTotal:/ {t=$2} /^MemAvailable:/ {a=$2}
         END {if(t && a!="") print "ram", t-a, t}' /proc/meminfo
    df -lkP | awk '($1 ~ /^\/dev\// || $6=="/") && $2>0 && !seen[$1]++ &&
        $1 !~ /^\/dev\/(loop|ram|sr)[0-9]/ && $6 !~ /^\/snap\// {
        t+=$2; u+=$3
    } END {if(t) printf "disk %.0f %.0f\n",u,t}'
    ;;
Darwin)
    top -l 2 -s 1 -n 0 | awk '/CPU usage:/ {idle=$(NF-1); n++}
        END {if(n>=2) print "cpu",100-idle,100}'
    vm_stat | awk -v total="$(sysctl -n hw.memsize)" '
        /page size of/ {size=$8}
        /^Pages (free|inactive|speculative):/ {available+=$NF}
        END {if(size && total) printf "ram %.0f %.0f\n",total-size*available,total}'
    # APFS volumes in a container share free space.
    df -lkP | awk '$1 ~ /^\/dev\/disk/ && $2>0 {
        pool=$1
        if ($6=="/" || $6 ~ /^\/System\/Volumes\//) sub(/s[0-9]+(s[0-9]+)?$/, "", pool)
        if(!seen[pool]++) {t+=$2; u+=$2-$4}
    } END {if(t) printf "disk %.0f %.0f\n",u,t}'
    ;;
esac
"""
COMMAND = "sh -c " + shlex.quote(_SCRIPT)
DETAIL_COMMAND = "sh -c " + shlex.quote(_SCRIPT + dashboard.DETAIL)
INTERVAL = 3


def format_usage(values):
    def percent(key):
        return f"{values[key]:.0f}%" if key in values else "—"
    return "    ".join(f"{key.upper()} {percent(key)}" for key in ("cpu", "ram", "disk"))


EMPTY = format_usage({})


class Sampler:
    def __init__(self):
        self.ticks = None
        self.metrics = dashboard.Metrics()

    def parse(self, output):
        values = {}
        for line in output.decode("ascii", "ignore").splitlines():
            parts = line.split()
            if len(parts) != 3 or parts[0] not in ("cpu", "ticks", "ram", "disk"):
                continue
            key = parts[0]
            try:
                used, total = map(float, parts[1:])
            except ValueError:
                continue
            if not math.isfinite(used) or not math.isfinite(total):
                continue
            if key == "ticks":
                previous, self.ticks = self.ticks, (used, total)
                if previous is None:
                    continue
                elapsed = used - previous[0]
                used, total = elapsed - (total - previous[1]), elapsed
                key = "cpu"
            if total > 0 and 0 <= used <= total:
                values[key] = 100 * (used / total)
        self.sample = self.metrics.snapshot(output, values)
        return format_usage(values)


def via_master(path, detail=False):
    # Refuse fallback to a new connection if the controlling SSH process exits.
    result = subprocess.run(
        ["/usr/bin/ssh", "-F", "/dev/null", "-S", str(path), "-T", "-n",
         "-o", "BatchMode=yes", "-o", "ProxyCommand=/bin/false", "--", "localhost", DETAIL_COMMAND if detail else COMMAND],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=7, check=True)
    return result.stdout


def via_transport(transport, detail=False):
    with transport.open_session(timeout=5) as channel:
        channel.settimeout(6)
        channel.set_combine_stderr(True)
        channel.exec_command(DETAIL_COMMAND if detail else COMMAND)
        channel.shutdown_write()
        output = bytearray()
        while len(output) < 32768:
            chunk = channel.recv(4096)
            if not chunk:
                return bytes(output)
            output.extend(chunk)
        raise ValueError("Oversized status response")


def start(read, publish, detailed=False):
    stopped = threading.Event()

    def monitor():
        sampler = Sampler()
        while not stopped.is_set():
            started = time.monotonic()
            try:
                text = sampler.parse(read())
            except Exception:
                # Servers can disallow exec channels while permitting a shell.
                text = sampler.parse(b"")
            if stopped.is_set():
                break
            if detailed:
                publish(text, sampler.sample)
            else:
                publish(text)
            interval = 30 if text == EMPTY and sampler.ticks is None else INTERVAL
            stopped.wait(max(1, interval - (time.monotonic() - started)))

    threading.Thread(target=monitor, daemon=True, name="Harbor usage").start()
    return stopped
