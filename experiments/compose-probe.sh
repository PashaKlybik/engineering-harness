#!/usr/bin/env bash
set -euo pipefail
export DEMO_IMAGE='busybox@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec'
unset DOCKER_HOST DOCKER_CONTEXT DOCKER_TLS DOCKER_TLS_VERIFY DOCKER_CERT_PATH
docker_cmd=(docker --host=unix:///var/run/docker.sock)
yaml="$(dirname "$0")/compose.yaml"
prefix="toolkitdemo$(date +%s)$$"
a="${prefix}a"
b="${prefix}b"
compose() {
  local project=$1
  shift
  "${docker_cmd[@]}" compose -f "$yaml" -p "$project" "$@"
}
cleanup() {
  compose "$a" down -v
  compose "$b" down -v
}
trap cleanup EXIT
compose "$a" up -d --no-build
compose "$b" up -d --no-build
addr_a=$(compose "$a" port probe 8080)
addr_b=$(compose "$b" port probe 8080)
test "$addr_a" != "$addr_b"
id_a=$(compose "$a" ps -q probe)
id_b=$(compose "$b" ps -q probe)
network() { "${docker_cmd[@]}" inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{$name}}{{end}}' "$1"; }
volume() { "${docker_cmd[@]}" inspect -f '{{range .Mounts}}{{.Name}}{{end}}' "$1"; }
test "$(network "$id_a")" = "${a}_default"
test "$(network "$id_b")" = "${b}_default"
test "$(volume "$id_a")" = "${a}_data"
test "$(volume "$id_b")" = "${b}_data"
fetch() { curl --noproxy 127.0.0.1 -fsS --retry 5 --retry-connrefused --max-time 2 "http://$1/"; }
test "$(fetch "$addr_a")" = "${id_a:0:12}"
test "$(fetch "$addr_b")" = "${id_b:0:12}"
compose "$a" down -v
test "$(fetch "$addr_b")" = "${id_b:0:12}"
assert_clean() {
  local project=$1 containers networks volumes
  containers=$("${docker_cmd[@]}" container ls -aq --filter "label=com.docker.compose.project=$project")
  networks=$("${docker_cmd[@]}" network ls -q --filter "label=com.docker.compose.project=$project")
  volumes=$("${docker_cmd[@]}" volume ls -q --filter "label=com.docker.compose.project=$project")
  test -z "$containers$networks$volumes"
}
assert_clean "$a"
compose "$b" down -v
assert_clean "$b"
trap - EXIT
printf 'Compose projects isolated on %s and %s; both cleaned\n' "$addr_a" "$addr_b"
