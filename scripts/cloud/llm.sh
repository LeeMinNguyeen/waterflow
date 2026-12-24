#!/bin/bash
# llm.sh start|stop   A local OpenAI-compatible model on http://127.0.0.1:8090/v1, for checking an AI provider.
#                     Optional: downloads about 1.1 GB on first start and needs huggingface.co and us.aws.cdn.hf.co allowed.
#                     LLM_CONTEXT sets the context size (default 4096).
set -euo pipefail
. "$(dirname "$0")/clean.sh"
. "$(dirname "$0")/env.sh"

BUILD=b13656
BUILD_SHA256=0e6edff6d2ca850c88bbfe83fa48c22886717be9ea0a80b22c8e6a035e92d42a
MODEL=qwen2.5-1.5b-instruct-q4_k_m.gguf
MODEL_SHA256=6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e
MODEL_URL=https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/$MODEL
DIR=$WF_HOME/llm

stop() {
  if [ -f "$STATE/llm.pid" ] && grep -qa llama-server "/proc/$(cat "$STATE/llm.pid")/cmdline" 2>/dev/null; then
    kill "$(cat "$STATE/llm.pid")"
  fi
  rm -f "$STATE/llm.pid"
}

start() {
  stop
  local server=$DIR/llama-$BUILD/llama-server
  mkdir -p "$DIR"
  if [ ! -x "$server" ]; then
    curl -fsSL -o "$DIR/llama.tgz" \
      "https://github.com/ggml-org/llama.cpp/releases/download/$BUILD/llama-$BUILD-bin-ubuntu-x64.tar.gz"
    echo "$BUILD_SHA256  $DIR/llama.tgz" | sha256sum --check --quiet
    tar xzf "$DIR/llama.tgz" -C "$DIR"
    rm "$DIR/llama.tgz"
  fi
  if [ ! -f "$DIR/$MODEL" ]; then
    curl -fL --retry 3 -o "$DIR/$MODEL.part" "$MODEL_URL" ||
      { echo "llm.sh: the model didn't download: allow huggingface.co and us.aws.cdn.hf.co" >&2; exit 1; }
    echo "$MODEL_SHA256  $DIR/$MODEL.part" | sha256sum --check --quiet
    mv "$DIR/$MODEL.part" "$DIR/$MODEL"
  fi
  chmod -R a+rX "$DIR"
  setsid "${DEV[@]}" LD_LIBRARY_PATH="$(dirname "$server")" "$server" -m "$DIR/$MODEL" --jinja --host 127.0.0.1 \
    --port 8090 -c "${LLM_CONTEXT:-4096}" -t 3 >"$STATE/llm.log" 2>&1 </dev/null &
  echo $! >"$STATE/llm.pid"
  for _ in $(seq 240); do
    curl -fs http://127.0.0.1:8090/health >/dev/null 2>&1 && break
    kill -0 "$(cat "$STATE/llm.pid")" 2>/dev/null || { tail -n 20 "$STATE/llm.log" >&2; exit 1; }
    sleep 0.5
  done
  curl -fs http://127.0.0.1:8090/health >/dev/null || { echo "llm.sh: not ready, see $STATE/llm.log" >&2; exit 1; }
  echo "llm.sh: http://127.0.0.1:8090/v1 ready"
}

case ${1:-} in
  start) start ;;
  stop) stop ;;
  *) echo "usage: llm.sh start|stop" >&2; exit 2 ;;
esac
