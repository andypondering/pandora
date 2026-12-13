# The `-uid` image: the project image with user `agent` at the host user's UID/GID, so files
# in `rw` mounts get the host user as owner and its `0600` files are readable through `ro` ones.
# Pandora builds it as `pandora-<key>-uid`; no build context (Dockerfile on stdin).
# Ref devcontainers, with the same rules:
# - another user has NEW_UID: no change;
# - another group has NEW_GID: keep agent's old GID.
# Also chowns /workspaces: a new volume mounted there takes this dir's owner.
ARG BASE_IMAGE
FROM $BASE_IMAGE

USER root
ARG NEW_UID
ARG NEW_GID
SHELL ["/bin/bash", "-c"]
RUN eval $(sed -n "s/^agent:[^:]*:\([^:]*\):\([^:]*\):[^:]*:\([^:]*\).*/OLD_UID=\1;OLD_GID=\2;HOME_DIR=\3/p" /etc/passwd); \
    eval $(sed -n "s/^\([^:]*\):[^:]*:${NEW_UID}:.*/EXISTING_USER=\1/p" /etc/passwd); \
    eval $(sed -n "s/^\([^:]*\):[^:]*:${NEW_GID}:.*/EXISTING_GROUP=\1/p" /etc/group); \
    if [ -z "$OLD_UID" ]; then \
        echo "pandora: no user agent in the image" >&2; exit 1; \
    elif [ "$OLD_UID" = "$NEW_UID" ] && [ "$OLD_GID" = "$NEW_GID" ]; then \
        echo "UID:GID already $NEW_UID:$NEW_GID."; \
    elif [ "$OLD_UID" != "$NEW_UID" ] && [ -n "$EXISTING_USER" ]; then \
        echo "User with UID exists ($EXISTING_USER=$NEW_UID): no change."; \
    else \
        if [ "$OLD_GID" != "$NEW_GID" ] && [ -n "$EXISTING_GROUP" ]; then \
            echo "Group with GID exists ($EXISTING_GROUP=$NEW_GID): keeping GID $OLD_GID."; \
            NEW_GID="$OLD_GID"; \
        fi; \
        echo "Updating UID:GID from $OLD_UID:$OLD_GID to $NEW_UID:$NEW_GID."; \
        sed -i -e "s/^\(agent:[^:]*:\)[^:]*:[^:]*/\1${NEW_UID}:${NEW_GID}/" /etc/passwd; \
        if [ "$OLD_GID" != "$NEW_GID" ]; then \
            sed -i -e "s/^\([^:]*:[^:]*:\)${OLD_GID}:/\1${NEW_GID}:/" /etc/group; \
        fi; \
        chown -R "$NEW_UID:$NEW_GID" "$HOME_DIR" /workspaces /var/lib/pandora/outbox; \
    fi

USER agent
