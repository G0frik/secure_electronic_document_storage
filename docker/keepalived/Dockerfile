# VRRP for the nginx pair: this container owns the network namespace (and the VIP); its nginx
# joins it with `network_mode: service:<this>`, so restarting nginx does not drop the VIP setup.
FROM alpine:3.20
RUN apk add --no-cache keepalived
COPY entrypoint.sh /entrypoint.sh
ENTRYPOINT ["/bin/sh", "/entrypoint.sh"]
