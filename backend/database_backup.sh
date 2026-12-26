# This body is appended to the job-specific variables by database_scripts.py.
set -euo pipefail
umask 077

native_connection() {
  mysql_client=$(command -v mysql || command -v mariadb) || return 1
  dump_client=$(command -v mysqldump || command -v mariadb-dump) || return 1
  local config
  for config in "$legacy_defaults" "$HOME/.my.cnf" '' /etc/mysql/debian.cnf; do
    mysql_args=(--protocol=socket)
    if [[ -n "$config" ]]; then
      [[ -r "$config" ]] || continue
      mysql_args=("--defaults-file=$config" --protocol=socket)
      if [[ "$config" == "$legacy_defaults" ]]; then mysql_args=("--defaults-file=$config"); fi
    fi
    if timeout 5s "$mysql_client" "${mysql_args[@]}" --connect-timeout=3 \
        --database="$database" --batch --execute='SELECT 1' </dev/null >/dev/null 2>&1; then
      return 0
    fi
  done
  return 1
}

docker_exec() {
  "${docker_cmd[@]}" exec "$1" sh -c '
    action=$1
    db=$2
    shift 2
    cli=$(command -v mysql || command -v mariadb) || exit 1
    dump=$(command -v mysqldump || command -v mariadb-dump) || exit 1
    if ! "$cli" --protocol=socket --connect-timeout=3 --database="$db" --batch --execute="SELECT 1" >/dev/null 2>&1; then
      user=${MYSQL_USER:-${MARIADB_USER:-}}
      password=${MYSQL_PASSWORD:-${MARIADB_PASSWORD:-}}
      file=${MYSQL_PASSWORD_FILE:-${MARIADB_PASSWORD_FILE:-}}
      if [ -z "$password" ] && [ -n "$file" ] && [ -r "$file" ]; then password=$(cat "$file"); fi
      if [ -z "$user" ] || ! MYSQL_PWD="$password" "$cli" --protocol=socket --connect-timeout=3 \
          --user="$user" --database="$db" --batch --execute="SELECT 1" >/dev/null 2>&1; then
        user=root
        password=${MYSQL_ROOT_PASSWORD:-${MARIADB_ROOT_PASSWORD:-}}
        file=${MYSQL_ROOT_PASSWORD_FILE:-${MARIADB_ROOT_PASSWORD_FILE:-}}
        if [ -z "$password" ] && [ -n "$file" ] && [ -r "$file" ]; then password=$(cat "$file"); fi
        MYSQL_PWD="$password" "$cli" --protocol=socket --connect-timeout=3 \
          --user="$user" --database="$db" --batch --execute="SELECT 1" >/dev/null 2>&1 || exit 1
      fi
      export MYSQL_PWD="$password"
      set -- --user="$user" "$@"
    fi
    [ "$action" = dump ] || exit 0
    version=$("$dump" --no-defaults --version) || exit 1
    case "$version" in *MariaDB*) ;; *) set -- --set-gtid-purged=OFF "$@" ;; esac
    exec "$dump" --protocol=socket "$@" --databases "$db"
  ' backup "$2" "$database" "${@:3}"
}

docker_connection() {
  command -v docker >/dev/null || return 1
  docker_cmd=(docker)
  if ! timeout 4s docker ps --quiet >/dev/null 2>&1; then
    docker_cmd=(sudo -n docker)
    timeout 4s "${docker_cmd[@]}" ps --quiet >/dev/null 2>&1 || return 1
  fi
}

detect_source() {
  local name image
  local -a matches=()
  if [[ -z "$source_hint" || "$source_hint" == local ]]; then
    if native_connection; then matches+=(local); fi
  fi
  if [[ "$source_hint" != local ]] && docker_connection; then
    if [[ "$source_hint" == docker:* ]]; then
      name=${source_hint#docker:}
      if docker_exec "$name" probe >/dev/null 2>&1; then matches+=("$source_hint"); fi
    else
      while read -r name image; do
        [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || continue
        case "${name,,} ${image,,}" in *mysql*|*mariadb*|*percona*) ;; *) continue ;; esac
        if docker_exec "$name" probe >/dev/null 2>&1; then matches+=("docker:$name"); fi
      done < <(timeout 4s "${docker_cmd[@]}" ps --format '{{.Names}} {{.Image}}')
    fi
  fi
  if (( ${#matches[@]} == 1 )); then
    printf '%s\n' "${matches[0]}"
  elif (( ${#matches[@]} > 1 )); then
    printf '__CDP_DB_CANDIDATE__ %s\n' "${matches[@]}" >&2
    echo '__CDP_DB_ERROR__ 多个实例可以访问同名数据库，请选择备份来源' >&2
    return 2
  else
    echo '__CDP_DB_ERROR__ 未找到可访问的数据库，请检查服务、备份账号或 Docker 权限' >&2
    return 3
  fi
}

mode=$1
if [[ "$mode" == detect ]]; then detect_source; exit; fi
source=$(cat "$2/source")
if [[ "$mode" == verify ]]; then
  case "$source" in
    local) native_connection ;;
    docker:*) docker_connection && docker_exec "${source#docker:}" probe >/dev/null 2>&1 ;;
    *) exit 1 ;;
  esac
  exit $?
fi
dump_args=(--single-transaction --quick --routines --events --triggers --hex-blob
           --no-tablespaces --skip-force "${exclusions[@]}")
if [[ "$source" == local ]]; then
  native_connection
  version=$("$dump_client" --no-defaults --version)
  if [[ "$version" != *MariaDB* ]]; then dump_args=(--set-gtid-purged=OFF "${dump_args[@]}"); fi
else
  docker_connection
fi

dump_database() {
  if [[ "$source" == local ]]; then
    "$dump_client" "${mysql_args[@]}" "${dump_args[@]}" "$@" --databases "$database"
  else
    docker_exec "${source#docker:}" dump "${dump_args[@]}" "$@"
  fi
}

if [[ "$mode" == preflight ]]; then
  # Exercise the actual dump options and table reads without exporting any rows.
  dump_database --where=0 >/dev/null
  exit
fi

archive_key=$(printf '%s\n%s\n' "$out" "$archive_name" | sha256sum)
index="$2/../archive-index/$(id -un)/${archive_key%% *}"
mkdir -p -- "$index"
tmp=$(mktemp "$out/.$prefix.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 143' TERM INT
dump_database | gzip -c > "$tmp"
identity=$(stat -c '%d:%i' -- "$tmp")
# Use the archived file's mtime and the server's system timezone.
unset TZ
for attempt in 1 2 3; do
  stamp=$(date -r "$tmp" +%Y%m%d-%H%M%S)
  final="$archive_name-$stamp.sql.gz"
  mv -n -- "$tmp" "$out/$final"
  if [[ ! -e "$tmp" ]]; then break; fi
  if (( attempt < 3 )); then sleep 1; touch -m -- "$tmp"; fi
done
[[ ! -e "$tmp" ]] || exit 1
printf '%s\n' "$identity" > "$index/$final"

# Track new filenames by inode; recognize older filenames that embed this job's ID.
shopt -s nullglob
owned_archives() {
  local marker name path date
  for marker in "$index/"*.sql.gz; do
    name=${marker##*/}
    path="$out/$name"
    date=${name#"$archive_name"-}
    [[ "$date" =~ ^[0-9]{8}-[0-9]{6}\.sql\.gz$ ]] || continue
    if [[ -f "$path" && ! -L "$path" && "$(stat -c '%d:%i' -- "$path")" == "$(cat -- "$marker")" ]]; then
      printf '%s\t%s\n' "$(stat -c %Y -- "$path")" "$name"
    else
      rm -f -- "$marker"
    fi
  done
  for path in "$out/$prefix"-????????T??????Z-??????.sql.gz; do
    name=${path##*/}
    date=${name#"$prefix"-}
    if [[ -f "$path" && ! -L "$path" && "$date" =~ ^[0-9]{8}T[0-9]{6}Z-[a-zA-Z0-9]{6}\.sql\.gz$ ]]; then
      printf '%s\t%s\n' "$(stat -c %Y -- "$path")" "$name"
    fi
  done
}
mapfile -t archives < <(owned_archives | sort -n | cut -f2)
remove=$((${#archives[@]} - retain))
if (( remove > 0 )); then
  for name in "${archives[@]:0:remove}"; do
    marker="$index/$name"
    if [[ "$name" == "$prefix-"* && "$name" == *Z-??????.sql.gz ]] ||
       [[ -f "$marker" && ! -L "$out/$name" && "$(stat -c '%d:%i' -- "$out/$name" 2>/dev/null)" == "$(cat -- "$marker")" ]]; then
      rm -f -- "$out/$name" "$marker"
    fi
  done
fi
