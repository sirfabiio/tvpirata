# TV Pirata (Kodi)

Repositório Kodi do add-on **TV Pirata** (`plugin.video.daddylive`).

## Instalar no Kodi
1. Definições → Sistema → Add-ons → ativar **Fontes desconhecidas**.
2. Definições → Gestor de ficheiros → **Adicionar fonte** → `https://SEU_UTILIZADOR.github.io/tvpirata/` → nome `tvpirata`.
3. Add-ons → **Instalar a partir de ficheiro zip** → `tvpirata` → `repository.tvpirata-1.0.0.zip`.
4. Add-ons → **Instalar a partir de repositório** → TV Pirata Repository → Add-ons de vídeo → **TV Pirata**.

## Publicar uma versão nova
1. Alterar o código em `src/plugin.video.daddylive/` e subir `version` no `addon.xml`.
2. `python build_repo.py SEU_UTILIZADOR`
3. Commit e push. O Kodi atualiza sozinho a partir do repositório.
