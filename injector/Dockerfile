FROM python:3.11-alpine
RUN apk add --no-cache bash docker-cli
WORKDIR /opt/injector
COPY bin/ /usr/local/bin/
COPY fix_server.py /opt/injector/fix_server.py
RUN chmod +x /usr/local/bin/inject /usr/local/bin/restore /usr/local/bin/lab-status
EXPOSE 8081
# Petit serveur HTTP qui n'expose QUE les remises en état du catalogue (jamais d'injection)
CMD ["python", "-u", "/opt/injector/fix_server.py"]
