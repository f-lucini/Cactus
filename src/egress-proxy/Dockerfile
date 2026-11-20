# The egress proxy of a cactus session (egress: allowlist): the official Python
# image and one standard-library script, nothing installed. Built locally by
# cactus (src/egress.py) and run read-only, as the host user, with no
# capabilities; the allowlist and the log directory are mounted at run time.
# checkov:skip=CKV_DOCKER_2: started and removed with each session (src/egress.py); nothing reads Docker's health status
FROM python:3.12-slim

COPY proxy.py /opt/cactus-egress/proxy.py

USER 65534:65534
ENTRYPOINT ["python3", "-I", "-u", "/opt/cactus-egress/proxy.py"]
