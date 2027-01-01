FROM python:3.12-alpine
RUN apk add --no-cache bash curl su-exec
COPY entrypoint.sh /usr/local/bin/notify-client-entrypoint
RUN chmod 0755 /usr/local/bin/notify-client-entrypoint
ENTRYPOINT ["/usr/local/bin/notify-client-entrypoint"]
