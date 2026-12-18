FROM nginx:1.27-alpine
# iptables et tc servent uniquement à l'injecteur (docker exec) pour simuler les pannes
RUN apk add --no-cache iptables iptables-legacy iproute2 iproute2-tc
COPY nginx.conf /etc/nginx/nginx.conf
COPY index.html /usr/share/nginx/html/index.html
EXPOSE 80
CMD ["sh", "-c", "mkdir -p /var/log/shield && exec nginx -g 'daemon off;'"]
