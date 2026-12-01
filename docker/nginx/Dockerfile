# nginx 1.30.8 (OpenSSL >= 3.5 for X25519MLKEM768) with the Alpine fixes published since the
# upstream image was built. Config and certificates are mounted by compose, not copied.
FROM nginx:1.30.8-alpine
RUN apk upgrade --no-cache
# Unprivileged: listens on 8080/8443 (compose maps 80/443), PID and temp files in /tmp.
USER nginx
