package library

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

const sessionName = "__Host-tg2media"
const lifetime = 12 * time.Hour

func mediaReturn(path string) string {
	if path == "/tasks" || path == "/processing" || path == "/telegram" || strings.HasPrefix(path, "/watch/") && validID.MatchString(strings.TrimPrefix(path, "/watch/")) {
		return path
	}
	return "/"
}

type attempts struct {
	count int
	until time.Time
}
type signins struct {
	sync.Mutex
	sessions map[string]session
	tries    map[string]attempts
	slots    chan struct{}
}

func (s *signins) admit(peer string) bool {
	s.Lock()
	defer s.Unlock()
	now := time.Now()
	a := s.tries[peer]
	if !now.Before(a.until) {
		if len(s.tries) >= 4096 {
			for k, v := range s.tries {
				if !now.Before(v.until) {
					delete(s.tries, k)
				}
			}
			if len(s.tries) >= 4096 {
				return false
			}
		}
		a = attempts{until: now.Add(time.Minute)}
	}
	if a.count >= 8 {
		return false
	}
	a.count++
	s.tries[peer] = a
	return true
}
func (s *signins) issue(w http.ResponseWriter, u identity, old, peer string) bool {
	var raw [32]byte
	rand.Read(raw[:])
	token := hex.EncodeToString(raw[:])
	s.Lock()
	defer s.Unlock()
	delete(s.tries, peer)
	delete(s.sessions, old)
	now := time.Now()
	for k, v := range s.sessions {
		if !now.Before(v.until) {
			delete(s.sessions, k)
		}
	}
	if len(s.sessions) >= 4096 {
		unavailable(w)
		return false
	}
	s.sessions[token] = session{u, now.Add(lifetime)}
	setSession(w, token, int(lifetime.Seconds()))
	return true
}
func setSession(w http.ResponseWriter, value string, age int) {
	http.SetCookie(w, &http.Cookie{Name: sessionName, Value: value, Path: "/", MaxAge: age, Secure: true, HttpOnly: true, SameSite: http.SameSiteLaxMode})
}

func (s *signins) valid(l *Library, r *http.Request, token string) (identity, bool) {
	s.Lock()
	v, ok := s.sessions[token]
	s.Unlock()
	if !ok || !time.Now().Before(v.until) {
		return identity{}, false
	}
	if v.user.Role != "admin" {
		var revision int
		if l.db.QueryRowContext(r.Context(), "SELECT revision FROM members WHERE name=? AND role=? AND role!='disabled'", v.user.Name, v.user.Role).Scan(&revision) != nil || revision != v.user.Revision {
			return identity{}, false
		}
	}
	return v.user, true
}

// PublicHandler never decorates the loopback handler: no Bot ingestion or Basic fallback.
func (l *Library) PublicHandler(authority, password string) (http.Handler, error) {
	if authority == "" || password != "" && !validPassword(password) {
		return nil, errLogin
	}
	admin := sha256.Sum256([]byte(password))
	site := l.routes()
	s := signins{sessions: make(map[string]session), tries: make(map[string]attempts), slots: make(chan struct{}, 2)}
	return headers(http.NewCrossOriginProtection().Handler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS == nil || !strings.EqualFold(r.Host, authority) {
			http.Error(w, "Invalid HTTPS host", 421)
			return
		}
		w.Header().Set("Strict-Transport-Security", "max-age=86400")
		if strings.HasPrefix(r.URL.Path, "/internal/") {
			http.NotFound(w, r)
			return
		}
		if r.URL.Path == "/" && os.Getenv("TG2CLOUD_MEDIA_ONBOARDING") == "1" && password == "" {
			if configured, err := l.adminConfigured(r.Context()); err == nil && !configured {
				http.Redirect(w, r, "/setup", http.StatusSeeOther)
				return
			}
		}
		// A new deployment has no administrator credential yet. Permit only
		// the first setup page and its same-origin form until one is saved.
		if r.URL.Path == "/setup" {
			configured, err := l.adminConfigured(r.Context())
			if err == nil && !configured && password == "" {
				site.ServeHTTP(w, asUser(r, identity{Name: "admin", Role: "admin"}))
				return
			}
		}
		var token string
		if c, e := r.Cookie(sessionName); e == nil {
			token = c.Value
		}
		switch r.URL.Path {
		case "/login":
			if r.Method == "GET" {
				l.render(w, r, listing{Login: true, Return: mediaReturn(r.URL.Query().Get("next"))})
				return
			}
			if r.Method != "POST" {
				w.WriteHeader(405)
				return
			}
			if !readForm(w, r) {
				return
			}
			peer, _, _ := net.SplitHostPort(r.RemoteAddr)
			if !s.admit(peer) {
				w.Header().Set("Retry-After", "60")
				http.Error(w, "登录尝试过多，请稍后再试。", 429)
				return
			}
			select {
			case s.slots <- struct{}{}:
				defer func() { <-s.slots }()
			default:
				unavailable(w)
				return
			}
			u, err := l.authenticate(r.Context(), admin, r.PostForm.Get("name"), r.PostForm.Get("password"))
			if err != nil {
				w.Header().Set("Content-Type", "text/html; charset=utf-8")
				w.WriteHeader(401)
				l.render(w, r, listing{Login: true, Return: mediaReturn(r.PostForm.Get("next")), Message: "账号或密码无效，或账号已停用。"})
				return
			}
			if s.issue(w, u, token, peer) {
				http.Redirect(w, r, mediaReturn(r.PostForm.Get("next")), 303)
			}
			return
		case "/logout":
			if r.Method != "POST" {
				w.WriteHeader(405)
				return
			}
			if !sameSite(r) {
				w.WriteHeader(403)
				return
			}
			s.Lock()
			delete(s.sessions, token)
			s.Unlock()
			setSession(w, "", -1)
			http.Redirect(w, r, "/login", 303)
			return
		}
		u, ok := s.valid(l, r, token)
		if !ok {
			if r.Method == "GET" && (r.URL.Path == "/" || strings.HasPrefix(r.URL.Path, "/watch/") || r.URL.Path == "/admin" || r.URL.Path == "/processing" || r.URL.Path == "/tasks" || r.URL.Path == "/telegram" || r.URL.Path == "/mounts" || r.URL.Path == "/accounts" || r.URL.Path == "/setup") {
				path := "/login"
				if next := mediaReturn(r.URL.Path); next != "/" {
					path += "?next=" + url.QueryEscape(next)
				}
				http.Redirect(w, r, path, 303)
				return
			}
			http.Error(w, "Login required", 401)
			return
		}
		site.ServeHTTP(w, asUser(r, u))
	}))), nil
}
