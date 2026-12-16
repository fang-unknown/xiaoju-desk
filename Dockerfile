FROM python:3.12-slim

WORKDIR /app
COPY app.py /app/app.py
COPY config.example.json /app/config.example.json

EXPOSE 8088
ENV PORT=8088

CMD ["python3", "/app/app.py"]
