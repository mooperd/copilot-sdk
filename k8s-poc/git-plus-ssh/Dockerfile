FROM debian:bookworm-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends openssh-server git git-lfs && \
    rm -rf /var/lib/apt/lists/* && \
    mkdir /run/sshd && \
    git lfs install --system

# Create git user
RUN adduser --disabled-password --gecos "" git && \
    mkdir -p /home/git/.ssh && \
    chmod 700 /home/git/.ssh && \
    chown git:git /home/git/.ssh

# Initialize bare repo
RUN git init --bare /home/git/repo.git && \
    chown -R git:git /home/git/repo.git

# Public key baked in at build time
ARG SSH_PUB_KEY=""
RUN echo "$SSH_PUB_KEY" > /home/git/.ssh/authorized_keys && \
    chmod 600 /home/git/.ssh/authorized_keys && \
    chown git:git /home/git/.ssh/authorized_keys

EXPOSE 22
CMD ["/usr/sbin/sshd", "-D", "-e"]
