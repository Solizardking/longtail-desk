# Long Tail Desk: stdlib-only Python, no dependencies.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PORT=8080
COPY longtail/ longtail/
COPY web/ web/
COPY server.py mcp_server.py snapshot.py graveyard_snapshot.py start.sh percolator_refs.example.json ./
RUN mkdir -p data && chmod +x start.sh
# COINGECKO_API_KEY comes from the host's secret store (fly secrets), never from the image.
EXPOSE 8080
CMD ["./start.sh"]
