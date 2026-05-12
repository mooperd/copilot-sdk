FROM debian:bookworm-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends openssh-server git && \
    rm -rf /var/lib/apt/lists/* && \
    mkdir /run/sshd

# Create git user
RUN adduser --disabled-password --gecos "" git && \
    mkdir -p /home/git/.ssh && \
    chmod 700 /home/git/.ssh && \
    chown git:git /home/git/.ssh

# Initialize bare repo with HEAD pointing to main
# Configure git identity for the git user (not root) so plumbing
# commands like commit-tree work when run via su -s ... git -c ...
RUN git init --bare /home/git/repo.git && \
    git -C /home/git/repo.git symbolic-ref HEAD refs/heads/main && \
    chown -R git:git /home/git/repo.git && \
    su -s /bin/sh git -c 'git config --global user.email "copilot-orchestrator@local"' && \
    su -s /bin/sh git -c 'git config --global user.name "Copilot Orchestrator"'

# Public key baked in at build time
ARG SSH_PUB_KEY=""
RUN echo "$SSH_PUB_KEY" > /home/git/.ssh/authorized_keys && \
    chmod 600 /home/git/.ssh/authorized_keys && \
    chown git:git /home/git/.ssh/authorized_keys

EXPOSE 22
CMD ["/usr/sbin/sshd", "-D", "-e"]
