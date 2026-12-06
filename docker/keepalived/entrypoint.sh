#!/bin/sh
# keepalived for one node of the nginx pair. PRIORITY: higher = preferred MASTER (it takes the VIP
# back when healthy). The node gives up the VIP while its nginx does not accept connections on 8443.
set -eu
: "${PRIORITY:?}" "${VIP:?}"
# A restarted container keeps its old PID files, and keepalived then refuses to start.
rm -rf /run/keepalived* /var/run/keepalived*
mkdir -p /etc/keepalived
# Health check calls busybox by name: keepalived resolves the nc symlink to busybox.
cat > /etc/keepalived/keepalived.conf <<EOF
global_defs {
  enable_script_security
  script_user root
}
vrrp_script nginx_up {
  script "/bin/busybox nc -z -w 1 127.0.0.1 8443"
  interval 1
  fall 2
  rise 2
}
vrrp_instance edge {
  state BACKUP
  interface eth0
  virtual_router_id 51
  priority ${PRIORITY}
  advert_int 1
  virtual_ipaddress {
    ${VIP}/24
  }
  track_script {
    nginx_up
  }
}
EOF
exec keepalived --dont-fork --log-console --log-detail -f /etc/keepalived/keepalived.conf
