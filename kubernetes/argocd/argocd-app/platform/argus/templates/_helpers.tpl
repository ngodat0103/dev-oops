{{- define "argus.name" -}}
{{- .Chart.Name -}}
{{- end -}}

{{/*
Trap: do not add the version label here, because a Deployment's selector is immutable.
Source: https://kubernetes.io/docs/concepts/workloads/controllers/deployment/#label-selector-updates
*/}}
{{- define "argus.selectorLabels" -}}
app.kubernetes.io/name: {{ include "argus.name" . }}
{{- end -}}

{{- define "argus.labels" -}}
{{ include "argus.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "argus.serviceAccountName" -}}
{{- default (include "argus.name" .) .Values.serviceAccount.name -}}
{{- end -}}
