#!/bin/bash
# Run the StackChan control server in the background.
#   ./run.sh start|stop|restart|status|logs|fg   (PORT=12800 by default)
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
cd "$(dirname "$SELF")"
PY=../.venv/bin/python
PORT=${PORT:-12800}
PID=.server.pid
LOG=server.log

running() { [ -f $PID ] && kill -0 "$(cat $PID)" 2>/dev/null; }

case "$1" in
  start)
    if running; then echo "already running (pid $(cat $PID))"; exit 0; fi
    nohup $PY server.py --port "$PORT" >> $LOG 2>&1 &
    echo $! > $PID
    sleep 1
    running && echo "started (pid $(cat $PID)) - UI: http://localhost:$PORT/  robot URL: http://$(ipconfig getifaddr en0):$PORT" \
            || { echo "failed to start, see $LOG"; tail -20 $LOG; exit 1; } ;;
  stop)
    running && kill "$(cat $PID)" && echo stopped || echo "not running"; rm -f $PID ;;
  restart) "$SELF" stop; "$SELF" start ;;
  status)
    if running; then echo "running (pid $(cat $PID))"; curl -s "localhost:$PORT/api/status"; echo; else echo "not running"; fi ;;
  logs) tail -f $LOG ;;
  fg) exec $PY server.py --port "$PORT" ;;
  *) echo "usage: $0 start|stop|restart|status|logs|fg"; exit 1 ;;
esac
