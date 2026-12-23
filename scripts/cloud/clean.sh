# Sourced first by each script: starts it again with only the variables it needs, so that installs and builds don't
# receive the session's tokens. It narrows what they see; it doesn't isolate them.
if [ -z "${WF_CLEAN:-}" ]; then
  keep=(WF_CLEAN=1)
  for name in PATH HOME LANG TZ TERM TMPDIR WF_HOME WF_DOCS WF_LANDING WF_FAKETIME \
    HTTP_PROXY HTTPS_PROXY NO_PROXY http_proxy https_proxy no_proxy \
    SSL_CERT_FILE CURL_CA_BUNDLE REQUESTS_CA_BUNDLE NODE_EXTRA_CA_CERTS GIT_SSL_CAINFO PIP_CERT PIP_CONFIG_FILE \
    UV_NATIVE_TLS UV_SYSTEM_CERTS UV_CACHE_DIR \
    NPM_CONFIG_USERCONFIG npm_config_cache npm_config_noproxy npm_config_https_proxy; do
    [ -z "${!name+set}" ] || keep+=("$name=${!name}")
  done
  exec env -i "${keep[@]}" "$BASH" "$0" "$@"
fi
