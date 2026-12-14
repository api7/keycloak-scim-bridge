{{- define "kcsb.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "kcsb.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{ include "kcsb.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "kcsb.selectorLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "kcsb.secretDir" -}}/var/run/secrets/keycloak-scim-bridge{{- end -}}

{{/* The config file, rendered from values. Secrets appear only as file paths. */}}
{{- define "kcsb.config" -}}
{{- $dir := include "kcsb.secretDir" . -}}
{{- $kc := .Values.keycloak -}}
{{- $keycloak := dict
  "url" (required "keycloak.url is required" $kc.url)
  "realm" (required "keycloak.realm is required" $kc.realm)
  "client_id" (required "keycloak.clientId is required" $kc.clientId)
  "client_secret" (dict "file" (printf "%s/keycloak/client-secret" $dir)) -}}
{{- $_ := required "keycloak.clientSecret.existingSecret is required" $kc.clientSecret.existingSecret -}}
{{- if $kc.caSecret.existingSecret -}}
{{- $_ := set $keycloak "ca_file" (printf "%s/keycloak/ca.pem" $dir) -}}
{{- end -}}
{{- $targets := list -}}
{{- if not .Values.targets -}}
{{- fail "targets must list at least one target" -}}
{{- end -}}
{{- range $i, $t := .Values.targets -}}
{{- $name := required (printf "targets[%d].name is required" $i) $t.name -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $name) -}}
{{- fail (printf "targets[%d].name must be a lowercase DNS label" $i) -}}
{{- end -}}
{{- $_ := required (printf "targets[%d].token.existingSecret is required" $i) ($t.token | default dict).existingSecret -}}
{{- $target := dict
  "name" $name
  "type" (required (printf "targets[%d].type is required" $i) $t.type)
  "scim_url" (required (printf "targets[%d].scimUrl is required" $i) $t.scimUrl)
  "token" (dict "file" (printf "%s/targets/%s/token" $dir $name)) -}}
{{- if $t.groups -}}
{{- $_ := set $target "groups" $t.groups -}}
{{- end -}}
{{- if and $t.caSecret $t.caSecret.existingSecret -}}
{{- $_ := set $target "ca_file" (printf "%s/targets/%s/ca.pem" $dir $name) -}}
{{- end -}}
{{- $targets = append $targets $target -}}
{{- end -}}
{{- $cfg := dict
  "keycloak" $keycloak
  "sync" (dict "interval_seconds" (int .Values.sync.intervalSeconds) "dry_run" .Values.sync.dryRun)
  "log" (dict "level" .Values.log.level)
  "targets" $targets -}}
{{- toYaml $cfg -}}
{{- end -}}
