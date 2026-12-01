#!/bin/sh
# Volumes do Coolify e bind mounts no Linux nascem como root. Este processo
# entra como root, entrega as pastas graváveis ao usuário zettel (uid 1000)
# e segue com o comando da imagem. /app/config pode estar montado só para
# leitura: não muda de dono.
set -eu

fix_tree() {
    dir=$1
    mkdir -p "$dir"
    owner=$(stat -c %u "$dir")
    if [ "$owner" != "1000" ]; then
        chown -R zettel:zettel "$dir"
    fi
    # chown não altera o modo. Uma pasta já do zettel e sem escrita precisa
    # de correção explícita; repetir o chown não a torna gravável.
    if ! gosu zettel test -w "$dir"; then
        echo "zettel-entrypoint: $dir pertence ao uid 1000 e não é gravável por esse usuário." >&2
        exit 1
    fi
}

fix_tree /app/data
fix_tree /app/vault
fix_tree /home/zettel/.cache

# Um volume vazio em /app/config esconde o YAML que veio na imagem.
# A cópia de fábrica fica fora desse caminho. Arquivo já presente permanece.
defaults=/opt/zettel-defaults/config
if [ -d "$defaults" ] && mkdir -p /app/config && [ -w /app/config ]; then
    cp -an "$defaults"/. /app/config/
fi

exec gosu zettel "$@"
