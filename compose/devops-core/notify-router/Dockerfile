FROM python:3.12-alpine
RUN adduser -D -H -u 10001 notify
WORKDIR /app
COPY app.py /app/app.py
USER notify
EXPOSE 8085
CMD ["python3", "/app/app.py"]