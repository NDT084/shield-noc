FROM alpine:3.20
RUN apk add --no-cache dnsmasq iptables iptables-legacy iproute2 iproute2-tc bind-tools
COPY lab.conf /etc/dnsmasq.d/lab.conf
COPY start-dnsmasq /usr/local/bin/start-dnsmasq
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /usr/local/bin/start-dnsmasq /entrypoint.sh
EXPOSE 53/udp 53/tcp
# dnsmasq n'est pas le PID 1 : on peut l'arrêter (panne DNS) sans arrêter le conteneur
ENTRYPOINT ["/entrypoint.sh"]
