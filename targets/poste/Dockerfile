FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/nginx.conf
COPY erreur.html /usr/share/nginx/html/erreur.html
USER nginx
EXPOSE 8080
CMD ["nginx", "-g", "daemon off;"]
