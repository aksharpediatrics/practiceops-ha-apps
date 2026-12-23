# Built on the Pi by Home Assistant when the App is installed or updated.
FROM python:3.12-alpine

# tzdata: office hours are New York time.
RUN apk add --no-cache tzdata

# Pillow: decodes camera pictures for the fridge and freezer display reader.
RUN pip install --no-cache-dir pillow==11.3.0

COPY agent.py display_reader.py sd_log.py /

CMD ["python", "-u", "/agent.py"]
