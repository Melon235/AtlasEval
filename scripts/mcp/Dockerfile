# Offline build context is a fresh directory containing site/ from stage_deps.py.
# The base image must contain Python 3.12 and git for a pinned PlanDAG snapshot.
ARG BASE=python:3.12
FROM ${BASE}
COPY --chmod=0755 site /opt/site
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/eval:/runtime:/opt/site HOME=/tmp
WORKDIR /tmp
ENTRYPOINT ["python","-m","atlaseval","mcp"]
