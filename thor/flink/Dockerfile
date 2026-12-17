# PyFlink 运行镜像：官方 Flink + Python 环境 + 作业代码
FROM flink:1.18.1-scala_2.12-java11

# BuildKit may supply private mirrors without baking their configuration into
# the image. Without secrets, apt and pip use their normal public indexes.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=secret,id=apt_sources,target=/etc/apt/sources.list \
    apt-get -o Acquire::Retries=3 update && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        python3 python3-pip python3-dev build-essential curl openjdk-11-jdk-headless && \
    ln -sf /usr/bin/python3 /usr/bin/python && \
    rm -rf /var/lib/apt/lists/*

# The upstream Flink image sets JAVA_HOME to its JRE path. PyFlink's pemja
# build needs the JDK headers. Resolve the apt-installed JDK from javac so the
# image remains usable on both arm64 (Apple Silicon) and amd64 (CI/Linux).
RUN JDK_HOME="$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")" && \
    ln -s "$JDK_HOME" /opt/jdk
ENV JAVA_HOME=/opt/jdk
ENV PATH=${JAVA_HOME}/bin:${PATH}

COPY thor/requirements-flink.txt /tmp/requirements-flink.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    --mount=type=secret,id=pip_conf,target=/etc/pip.conf \
    python3 -m pip install -r /tmp/requirements-flink.txt && python3 -m pip check

RUN jar=flink-sql-connector-kafka-3.1.0-1.18.jar && \
    curl -fsSL --retry 3 -o "/opt/flink/lib/$jar" \
        "https://repo.maven.apache.org/maven2/org/apache/flink/flink-sql-connector-kafka/3.1.0-1.18/$jar" && \
    echo "ad001ada5a43aca44341790a1e28135c808034be2e6b6b47e0394ad8d4d2bf0b  /opt/flink/lib/$jar" | sha256sum -c -

# Use the filesystem plugin that ships with this exact Flink distribution.
RUN mkdir -p /opt/flink/plugins/s3-fs-hadoop && \
    cp /opt/flink/opt/flink-s3-fs-hadoop-1.18.1.jar /opt/flink/plugins/s3-fs-hadoop/

COPY thor/flink/configure-flink.sh /opt/flink/configure-flink.sh
RUN chmod +x /opt/flink/configure-flink.sh

COPY thor/flink/risk_job.py /opt/jobs/risk_job.py
COPY thor/flink/metrics_transform.py /opt/jobs/metrics_transform.py

# The compose checkpoint volume is mounted at runtime.  Seed the mount point
# with the Flink service user's ownership so a newly-created named volume is
# writable by the non-root `flink` user (existing volumes are repaired by the
# deployment check once).
RUN mkdir -p /opt/flink/checkpoints && \
    chown -R flink:flink /opt/flink/checkpoints /opt/jobs
