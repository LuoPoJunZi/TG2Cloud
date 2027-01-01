package library

import (
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	"database/sql"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Mirrors the project's local client policy. No proxy headers are trusted.
var blocked = regexp.MustCompile("(?i)(^|[^a-z0-9_-])(ClaudeBot|Claude-SearchBot|Claude-User|Claude-Agent|anthropic-ai|Claude-Web|claude-code|claude-cli|claude-desktop|claude-mcp|anthropicbot)([^a-z0-9_-]|$)")

func (l *Library) Handler(password string) (http.Handler, error) {
	if password != "" && !validPassword(password) {
		return nil, errors.New("use a private password of at least 16 bytes")
	}
	if password == "" && os.Getenv("TG2CLOUD_MEDIA_ONBOARDING") != "1" {
		return nil, errors.New("新安装需由部署包启用网站首次设置向导")
	}
	// A new Media deployment is reached through its local Nginx proxy. Use the
	// same centered, cookie-based browser flow as the public HTTPS handler so
	// the browser never falls back to a Basic Auth dialog. The legacy handler
	// remains unchanged for older password-managed installations and loopback
	// Bot tests.
	if password == "" {
		return l.webHandler("", true, "")
	}
	expected := sha256.Sum256([]byte(password))
	site := l.routes()
	return headers(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// The service health probe uses a separate secret. It is only accepted
		// on the loopback listener and never becomes a browser login credential.
		if r.URL.Path == "/health" {
			if key := os.Getenv("TG2CLOUD_MEDIA_HEALTH_KEY"); key != "" && isLoopback(r) && subtle.ConstantTimeCompare([]byte(r.Header.Get("X-TG2Cloud-Health")), []byte(key)) == 1 {
				site.ServeHTTP(w, asUser(r, identity{Name: "admin", Role: "admin"}))
				return
			}
		}
		user, pass, ok := r.BasicAuth()
		valid := false
		if ok && user == "admin" {
			if password != "" {
				got := sha256.Sum256([]byte(pass))
				valid = subtle.ConstantTimeCompare(got[:], expected[:]) == 1
			} else if salt, digest, configured, err := l.adminCredential(r.Context()); err == nil && configured {
				valid = validPassword(pass) && subtle.ConstantTimeCompare(derive(pass, salt), digest) == 1
			}
		}
		if !valid {
			// A new installation has no password until the first setup form is
			// submitted. Only that form is reachable in this temporary state.
			configured, err := l.adminConfigured(r.Context())
			if err == nil && !configured && password == "" && r.URL.Path == "/setup" {
				site.ServeHTTP(w, asUser(r, identity{Name: "admin", Role: "admin"}))
				return
			}
			w.Header().Set("WWW-Authenticate", `Basic realm="TG2Cloud Media", charset="UTF-8"`)
			http.Error(w, "Login required", 401)
			return
		}
		site.ServeHTTP(w, asUser(r, identity{Name: "admin", Role: "admin"}))
	})), nil
}

func isLoopback(r *http.Request) bool {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

func (l *Library) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{$}", l.home)
	mux.HandleFunc("GET /media-icon.png", restricted(false, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "image/png")
		_, _ = w.Write(adminIcon)
	}))
	mux.HandleFunc("GET /admin", restricted(false, l.home))
	mux.HandleFunc("GET /setup", restricted(true, l.setup))
	mux.HandleFunc("POST /setup", restricted(true, l.setupAction))
	mux.HandleFunc("GET /tasks", restricted(true, l.taskPage))
	mux.HandleFunc("GET /processing", restricted(true, l.controlPage))
	mux.HandleFunc("POST /processing", restricted(true, l.changeControl))
	mux.HandleFunc("GET /mounts", restricted(true, l.mountPage))
	mux.HandleFunc("POST /mounts", restricted(true, l.changeMount))
	mux.HandleFunc("GET /telegram", restricted(true, l.telegram))
	mux.HandleFunc("POST /telegram", restricted(true, l.telegramAction))
	mux.HandleFunc("GET /api/tasks", restricted(true, l.tasks))
	mux.HandleFunc("POST /api/tasks", restricted(true, l.changeTasks))
	mux.HandleFunc("GET /categories", restricted(false, l.manageCategories))
	mux.HandleFunc("POST /categories", restricted(false, l.changeCategory))
	mux.HandleFunc("POST /personal/{id}", l.personal)
	mux.HandleFunc("POST /history/clear", l.clearHistory)
	mux.HandleFunc("GET /admin/{id}", restricted(false, l.edit))
	mux.HandleFunc("POST /admin/{id}", restricted(false, l.save))
	mux.HandleFunc("GET /accounts", restricted(true, l.accounts))
	l.driveRoutes(mux)
	mux.HandleFunc("POST /accounts", restricted(true, l.changeMember))
	mux.HandleFunc("GET /watch/{id}", l.watch)
	mux.HandleFunc("GET /api/videos", l.list)
	mux.HandleFunc("GET /api/archive", restricted(true, func(w http.ResponseWriter, r *http.Request) {
		status, err := l.Status(r.Context())
		if err != nil {
			unavailable(w)
			return
		}
		writeJSON(w, status)
	}))
	mux.HandleFunc("GET /api/videos/{id}", func(w http.ResponseWriter, r *http.Request) {
		if v, ok := l.display(w, r); ok {
			writeJSON(w, v)
		}
	})
	mux.HandleFunc("GET /cover/{id}", l.serveCover)
	mux.HandleFunc("GET /preview/{id}", l.servePreview)
	mux.HandleFunc("GET /storyboard/{id}", l.servePreview)
	mux.HandleFunc("GET /play/{id}", l.play)
	mux.HandleFunc("GET /health", restricted(true, func(w http.ResponseWriter, r *http.Request) {
		var count int
		if l.db.QueryRowContext(r.Context(), "SELECT EXISTS(SELECT 1 FROM videos)").Scan(&count) != nil {
			unavailable(w)
			return
		}
		writeJSON(w, map[string]bool{"ready": true})
	}))
	return http.NewCrossOriginProtection().Handler(mux)
}

func headers(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "private, no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; img-src 'self'; media-src 'self' https://*.115.com https://*.115cdn.com https://*.115cdn.net; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
		if blocked.MatchString(r.UserAgent()) {
			http.Error(w, "Forbidden", 403)
			return
		}
		next.ServeHTTP(w, r)
	})
}
func unavailable(w http.ResponseWriter) { http.Error(w, "Media unavailable", 503) }
func writeJSON(w http.ResponseWriter, value any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(value)
}
func (l *Library) item(w http.ResponseWriter, r *http.Request) (Video, bool) {
	v, err := l.Get(r.Context(), r.PathValue("id"))
	if errors.Is(err, sql.ErrNoRows) {
		http.NotFound(w, r)
	} else if err != nil {
		unavailable(w)
	}
	return v, err == nil
}
func (l *Library) page(w http.ResponseWriter, r *http.Request) (listing, bool) {
	q := strings.TrimSpace(r.URL.Query().Get("q"))
	page := 1
	var err error
	if raw := r.URL.Query().Get("page"); raw != "" {
		page, err = strconv.Atoi(raw)
	}
	if err != nil || page < 1 || page > 1000000 || len(q) > 512 {
		http.Error(w, "Invalid query", 400)
		return listing{}, false
	}
	result := listing{User: principal(r), View: r.URL.Query().Get("view"), Query: q, Prev: page - 1, Category: r.URL.Query().Get("category"), Sort: r.URL.Query().Get("sort"), Admin: r.URL.Path == "/admin"}
	result.Mount = r.URL.Query().Get("mount")
	if result.Mount != "" && (result.View != "mounted" || !alias.MatchString(result.Mount)) || viewWhere(result.View) == "" || result.Admin && result.View != "" {
		http.Error(w, "Invalid view", 400)
		return listing{}, false
	}
	if len(result.Category) > 1024 || (result.Sort != "" && result.Sort != "old" && result.Sort != "size" && result.Sort != "duration") {
		http.Error(w, "Invalid filter", 400)
		return listing{}, false
	}
	items, err := l.browse(r.Context(), result, (page-1)*24)
	if err != nil {
		unavailable(w)
		return listing{}, false
	}
	result.Items = items
	if len(items) > 24 {
		result.Items = items[:24]
		result.Next = page + 1
	}
	return result, true
}
func (l *Library) list(w http.ResponseWriter, r *http.Request) {
	if result, ok := l.page(w, r); ok {
		writeJSON(w, result)
	}
}
func (l *Library) servePreview(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if !validID.MatchString(id) {
		http.NotFound(w, r)
		return
	}
	query, mime := "SELECT clip FROM previews JOIN catalog ON id=video WHERE video=?", "video/mp4"
	if r.Pattern == "GET /storyboard/{id}" {
		query, mime = "SELECT sheet FROM previews JOIN catalog ON id=video WHERE video=?", "image/jpeg"
	}
	var data []byte
	err := l.db.QueryRowContext(r.Context(), query, id).Scan(&data)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		unavailable(w)
		return
	}
	if len(data) == 0 {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Type", mime)
	http.ServeContent(w, r, id, time.Time{}, bytes.NewReader(data))
}
func (l *Library) serveCover(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if !validID.MatchString(id) {
		http.NotFound(w, r)
		return
	}
	var data []byte
	err := l.db.QueryRowContext(r.Context(), "SELECT cover FROM videos JOIN catalog USING(id) WHERE id=?", id).Scan(&data)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		unavailable(w)
		return
	}
	if len(data) == 0 {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Type", "image/jpeg")
	w.Header().Set("Content-Length", strconv.Itoa(len(data)))
	if r.Method != "HEAD" {
		_, _ = w.Write(data)
	}
}
func (l *Library) play(w http.ResponseWriter, r *http.Request) {
	// A seek needs the original remote name and visibility, not preview
	// metadata or the user-edited title. Keep the catalog's mount filter.
	var v Video
	id := r.PathValue("id")
	if !validID.MatchString(id) {
		http.NotFound(w, r)
		return
	}
	err := l.db.QueryRowContext(r.Context(), "SELECT id,original,bytes,mime,state FROM catalog WHERE id=?", id).Scan(&v.ID, &v.Title, &v.Size, &v.MIME, &v.State)
	if errors.Is(err, sql.ErrNoRows) {
		http.NotFound(w, r)
		return
	}
	if err != nil {
		unavailable(w)
		return
	}
	if span := r.Header.Get("Range"); span != "" {
		if _, _, valid := byteRange(span, v.Size); !valid || len(r.Header.Values("Range")) != 1 {
			w.Header().Set("Content-Range", "bytes */"+strconv.FormatInt(v.Size, 10))
			w.WriteHeader(http.StatusRequestedRangeNotSatisfiable)
			return
		}
	}
	if v.State == "mounted" {
		if !l.playIndex(w, r, v) {
			http.NotFound(w, r)
		}
		return
	}
	triedRemote := false
	if v.State != "local" {
		if j, e := l.job(r.Context(), v.ID); e == nil && j.Verified != 0 {
			triedRemote = true
			if l.streamRemote(w, r, v, j, "") {
				return
			}
		}
	}
	if r.Context().Err() != nil {
		return
	}
	gate := l.gate(v.ID)
	gate.RLock()
	f, info, err := regular(filepath.Join(l.files, v.ID))
	if err != nil {
		gate.RUnlock()
		if !triedRemote {
			// A concurrent archive may have released the local file.
			if j, e := l.job(r.Context(), v.ID); e == nil && j.Verified != 0 && l.streamRemote(w, r, v, j, "") {
				return
			}
		}
		unavailable(w)
		return
	}
	defer gate.RUnlock()
	defer f.Close()
	if info.Size() != v.Size {
		unavailable(w)
		return
	}
	w.Header().Set("Content-Type", v.MIME)
	w.Header().Set("Content-Disposition", "inline")
	http.ServeContent(w, r, v.ID, info.ModTime(), f)
}
