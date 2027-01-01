FROM python:3.12-alpine
RUN adduser -D -H -u 10001 notify \
    && mkdir -p /var/lib/notify-router \
    && chown notify:notify /var/lib/notify-router \
    && chmod 700 /var/lib/notify-router
WORKDIR /app
COPY app.py notify_secrets.py interaction_store.py notify_client.py notify_agent.py notify_config.py notify_provision.py install-client.sh /app/
USER notify
EXPOSE 8085
CMD ["python3", "/app/app.py"]