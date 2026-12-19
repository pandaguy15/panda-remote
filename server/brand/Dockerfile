# panda-brand runtime: Python + Pillow (raster re-encoding, favicon sizes), defusedxml
# (safe SVG parsing) and rsvg-convert (SVG -> PNG for favicons / social image).
# The application code is NOT baked in: it is mounted read-only from server/brand/
# (like panda-audit), so a code change deploys without a rebuild.
FROM alpine:3.21
RUN apk add --no-cache python3 py3-pillow py3-defusedxml rsvg-convert font-dejavu \
 && python3 -c "import PIL, defusedxml" && rsvg-convert --version
USER 65534:65534
WORKDIR /app
CMD ["python3", "-u", "/app/brand.py", "serve"]
