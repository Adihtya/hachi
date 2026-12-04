FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Create a dedicated non-root user before installing the package.
# UID 10001 is a conventional non-root UID that avoids conflicts with well-known
# system UIDs (0-999 on Debian/Ubuntu) while being below the 65535 nobody range.
#
# Pre-create the XDG dirs Hachi uses (platformdirs → ~/.config|.local/share|.local/state
# |.cache /hachi) owned by the non-root user. The compose recipe mounts named volumes onto
# these paths. A named volume initializes from the image directory it covers, so it inherits
# this `hachi` ownership and the non-root user can write to it. (A host bind mount would be
# created root-owned and break writes for uid 10001, which is why the recipe uses named volumes.)
RUN useradd --create-home --uid 10001 hachi \
 && mkdir -p /home/hachi/.config/hachi \
             /home/hachi/.local/share/hachi \
             /home/hachi/.local/state/hachi \
             /home/hachi/.cache/hachi \
 && chown -R hachi:hachi /home/hachi

WORKDIR /app

# Install the package as root (pip needs write access to site-packages), then
# hand ownership of the working directory to the non-root user.
COPY pyproject.toml README.md /app/
COPY src /app/src
# Optional extras, such as "[memory]" for semantic memory (ADR-0009):
#   docker build --build-arg HACHI_EXTRAS="[memory]" .
ARG HACHI_EXTRAS=""
RUN pip install --no-cache-dir ".${HACHI_EXTRAS}" && chown -R hachi:hachi /app

# Switch to the non-root user for all subsequent layers and at runtime.
USER hachi

EXPOSE 8787

CMD ["hachi", "gateway", "--host", "0.0.0.0", "--port", "8787", "--runtime"]
