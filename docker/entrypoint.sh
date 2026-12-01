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

# Um volume vazio em /app/config esconde o YAML da imagem. O diretório do
# volume já existe, e cp -n não grava dentro de um destino que já existe.
# Cada arquivo ausente é copiado; um config.yaml que já esteja lá permanece.
seed_config() {
    src=/opt/zettel-defaults/config
    dest=/app/config
    if [ ! -d "$src" ]; then
        echo "zettel-entrypoint: falta a config de fábrica em $src" >&2
        exit 1
    fi
    if [ -f "$dest/config.yaml" ]; then
        return 0
    fi
    # Um mount só para leitura esconde o config da imagem e não aceita a cópia.
    # O Dockerfile não desfaz esse volume; ele precisa sair ou trazer os YAML.
    if [ -d "$dest" ] && [ ! -w "$dest" ]; then
        echo "zettel-entrypoint: $dest está montado só para leitura e sem config.yaml. Retire esse volume ou monte um diretório que já tenha os arquivos." >&2
        exit 1
    fi
    mkdir -p "$dest"
    for item in "$src"/*; do
        [ -e "$item" ] || continue
        name=${item##*/}
        if [ ! -e "$dest/$name" ]; then
            cp -a "$item" "$dest/$name"
        fi
    done
    if [ ! -f "$dest/config.yaml" ]; then
        echo "zettel-entrypoint: $dest/config.yaml ausente; o volume de config não recebeu a cópia." >&2
        exit 1
    fi
}

seed_config

exec gosu zettel "$@"
