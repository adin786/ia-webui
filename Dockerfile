FROM python:3.14-alpine

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --no-cache-dir --no-compile internetarchive==5.13.0
COPY app.py setup.py zip_member.py index.html login.html app.js login.js app.css ./
USER 1000:1000
EXPOSE 8080
CMD ["python", "/app/app.py"]
