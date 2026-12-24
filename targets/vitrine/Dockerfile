FROM nginx:1.27-alpine
# qrencode dessine le QR code sur place, sans service extérieur
RUN apk add --no-cache libqrencode-tools
COPY nginx.conf /etc/nginx/nginx.conf
COPY erreur.html suivi.js /usr/share/nginx/html/
COPY page-qr.sh /usr/local/bin/page-qr
RUN chmod 644 /usr/share/nginx/html/* /etc/nginx/nginx.conf && chmod 755 /usr/local/bin/page-qr
USER nginx
# Sécurité : si on oublie de couper, la vitrine s'arrête seule au bout de 4 heures
CMD ["timeout", "14400", "nginx", "-g", "daemon off;"]
