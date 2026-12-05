{{- define "trollm.labels" -}}
app.kubernetes.io/name: trollm
app.kubernetes.io/instance: {{ .root.Release.Name | quote }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "trollm.podSecurityContext" -}}
runAsNonRoot: true
{{- if eq .Values.security.platform "kubernetes" }}
runAsUser: {{ .Values.security.runAsUser | int }}
runAsGroup: {{ .Values.security.runAsGroup | int }}
{{- end }}
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{- define "trollm.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop:
    - ALL
{{- end }}

{{- define "trollm.readiness" -}}
exec:
  command:
    - {{ . }}
    - --healthcheck
periodSeconds: 5
timeoutSeconds: 3
{{- end }}

{{- define "trollm.image" -}}
{{ printf "%s@%s" .repository .digest | quote }}
{{- end }}

{{- define "trollm.pullSecrets" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- range . }}
  - name: {{ . | quote }}
  {{- end }}
{{- end }}
{{- end }}

{{- define "trollm.storageSecurityContext" -}}
fsGroupChangePolicy: OnRootMismatch
{{- if ne .persistence.fsGroup nil }}
fsGroup: {{ .persistence.fsGroup | int }}
{{- else if eq .root.Values.security.platform "kubernetes" }}
fsGroup: {{ .root.Values.security.runAsGroup | int }}
{{- end }}
{{- end }}

{{- define "trollm.claim" -}}
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ .root.Release.Name }}-{{ .component }}-data
  labels:
    {{- include "trollm.labels" . | nindent 4 }}
  annotations:
    helm.sh/resource-policy: keep
    argocd.argoproj.io/sync-options: Prune=false,Delete=false
spec:
  accessModes:
    - ReadWriteOnce
  {{- with .persistence.storageClass }}
  storageClassName: {{ . | quote }}
  {{- end }}
  resources:
    requests:
      storage: {{ .persistence.size | quote }}
{{- end }}

{{- define "trollm.edge.container" -}}
- name: edge
  image: {{ include "trollm.image" .root.Values.edge.image }}
  command: ["/usr/sbin/nginx"]
  args: ["-c", "/etc/trollm-edge/nginx.conf", "-g", "daemon off;"]
  ports:
    - name: edge
      containerPort: {{ .port }}
  securityContext:
    {{- include "trollm.containerSecurityContext" . | nindent 4 }}
  readinessProbe:
    tcpSocket:
      port: edge
  resources:
    requests:
      cpu: 20m
      memory: 32Mi
    limits:
      memory: 128Mi
  volumeMounts:
    - name: edge-config
      mountPath: /etc/trollm-edge
      readOnly: true
    - name: edge-scratch
      mountPath: /tmp
{{- end }}

{{- define "trollm.edge.volumes" -}}
- name: edge-config
  configMap:
    name: {{ .root.Release.Name }}-{{ .name }}-edge
- name: edge-scratch
  emptyDir:
    sizeLimit: 16Mi
{{- end }}

{{- define "trollm.oidc.container" -}}
- name: oidc
  image: {{ include "trollm.image" .root.Values.oidcProxy.image }}
  args:
    - --provider=oidc
    - {{ printf "--oidc-issuer-url=%s" .access.oidc.issuer | quote }}
    - {{ printf "--redirect-url=https://%s/oauth2/callback" .access.host | quote }}
    - --scope=openid email profile
    - --code-challenge-method=S256
    - --insecure-oidc-skip-nonce=false
    - --http-address=127.0.0.1:4180
    - --upstream=http://127.0.0.1:8080/
    - --upstream-timeout=65s
    - --authenticated-emails-file=/etc/trollm-edge/operator
    - --skip-provider-button=true
    - --api-route=^/api(/|$)
    - {{ printf "--cookie-name=__Host-trollm-%s" .name | quote }}
    - --cookie-secure=true
    - --cookie-httponly=true
    - --cookie-samesite=lax
    - --cookie-expire=8h
    - --session-cookie-minimal=true
    - --pass-host-header=true
    - --pass-basic-auth=false
    - --pass-authorization-header=false
    - --pass-user-headers=false
    - --skip-jwt-bearer-tokens=false
    - --request-logging=false
    - --auth-logging=false
    {{- if .access.oidc.caConfigMap }}
    - --provider-ca-file=/etc/trollm-oidc-ca/ca.pem
    {{- end }}
  env:
    - name: OAUTH2_PROXY_CLIENT_ID
      valueFrom:
        secretKeyRef:
          name: {{ .access.oidc.existingSecret | quote }}
          key: client-id
    - name: OAUTH2_PROXY_CLIENT_SECRET
      valueFrom:
        secretKeyRef:
          name: {{ .access.oidc.existingSecret | quote }}
          key: client-secret
    - name: OAUTH2_PROXY_COOKIE_SECRET
      valueFrom:
        secretKeyRef:
          name: {{ .access.oidc.existingSecret | quote }}
          key: cookie-secret
  securityContext:
    {{- include "trollm.containerSecurityContext" . | nindent 4 }}
  resources:
    requests:
      cpu: 20m
      memory: 32Mi
    limits:
      memory: 128Mi
  volumeMounts:
    - name: edge-config
      mountPath: /etc/trollm-edge
      readOnly: true
    {{- if .access.oidc.caConfigMap }}
    - name: oidc-ca
      mountPath: /etc/trollm-oidc-ca
      readOnly: true
    {{- end }}
{{- end }}

{{- define "trollm.oidc.volumes" -}}
{{- if .access.oidc.caConfigMap }}
- name: oidc-ca
  configMap:
    name: {{ .access.oidc.caConfigMap | quote }}
    items:
      - key: {{ .access.oidc.caKey | quote }}
        path: ca.pem
{{- end }}
{{- end }}

{{- define "trollm.edge.config" -}}
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events {
  worker_connections 1024;
}
http {
  access_log off;
  server_tokens off;
  client_body_temp_path /tmp/client;
  proxy_temp_path /tmp/proxy;
  fastcgi_temp_path /tmp/fastcgi;
  uwsgi_temp_path /tmp/uwsgi;
  scgi_temp_path /tmp/scgi;
  {{- if .access.oidc }}
  map "$request_method:$http_origin" $allowed_origin {
    default 0;
    "GET:" 1;
    "HEAD:" 1;
    ~^[-A-Z]+:https://{{ regexReplaceAll "[.]" .access.host "[.]" }}$ 1;
  }
  {{- end }}
  server {
    listen {{ .port }};
    {{- if .access.oidc }}
    client_max_body_size 64m;
    {{- else }}
    client_max_body_size 16m;
    {{- end }}
    default_type application/json;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header Referrer-Policy no-referrer always;
    add_header Cache-Control no-store always;
    if ($http_host != "{{ .access.host }}") {
      return 421;
    }
    if ($http_x_forwarded_proto != "https") {
      return 403;
    }
    {{- if .access.oidc }}
    if ($allowed_origin = 0) {
      return 403 '{"error":{"code":"ORIGIN_DENIED","message":"This request is outside the configured origin."}}';
    }
    location = /ping { return 404; }
    location = /ready { return 404; }
    {{- end }}
    location / {
      proxy_pass http://127.0.0.1:{{ if .access.oidc }}4180{{ else }}8080{{ end }};
      proxy_http_version 1.1;
      proxy_request_buffering off;
      proxy_buffering off;
      proxy_read_timeout 70s;
      proxy_hide_header Cache-Control;
      proxy_hide_header Referrer-Policy;
      proxy_set_header Connection "";
      proxy_set_header Host $http_host;
      proxy_set_header X-Forwarded-Proto https;
      proxy_set_header X-Forwarded-Host "";
      proxy_set_header X-Forwarded-Uri "";
      proxy_set_header X-Forwarded-Email "";
      proxy_set_header X-Forwarded-User "";
      proxy_set_header X-Forwarded-Groups "";
      proxy_set_header X-Forwarded-Access-Token "";
    }
  }
}
{{- end }}
