#!/bin/sh
set -eu

api_base=${VITE_API_BASE_URL:-/api}
csrf_cookie_name=${VITE_CSRF_COOKIE_NAME:-share_sentinel_csrf}
csrf_header_name=${VITE_CSRF_HEADER_NAME:-x-csrf-token}

# Clients append slash-prefixed routes to this API prefix.
while [ "${api_base%/}" != "$api_base" ]; do
  api_base=${api_base%/}
done

# Match the entire value. Line-oriented regexes can admit a newline/backslash
# that changes the meaning of the JavaScript string emitted below.
case "$api_base" in
  /*) ;;
  *) echo "ERROR: VITE_API_BASE_URL must be a non-root same-origin API path, such as /api" >&2; exit 1 ;;
esac
case "$api_base" in
  //*|*[!A-Za-z0-9._~/-]*|*/./*|*/../*|*/.|*/..)
    echo "ERROR: VITE_API_BASE_URL must be a non-root same-origin API path, such as /api" >&2; exit 1 ;;
esac
case "$csrf_cookie_name" in
  ''|*[!A-Za-z0-9_-]*)
    echo "ERROR: VITE_CSRF_COOKIE_NAME contains unsupported characters" >&2; exit 1 ;;
esac
case "$csrf_header_name" in
  ''|*[!A-Za-z0-9-]*)
    echo "ERROR: VITE_CSRF_HEADER_NAME contains unsupported characters" >&2; exit 1 ;;
esac

target=/usr/share/nginx/html/runtime-config.js
temporary=${target}.tmp
printf 'window.__SHARE_SENTINEL_CONFIG__ = Object.freeze({apiBase:"%s",csrfCookieName:"%s",csrfHeaderName:"%s"});\n' \
  "$api_base" "$csrf_cookie_name" "$csrf_header_name" > "$temporary"
chmod 644 "$temporary"
mv "$temporary" "$target"
