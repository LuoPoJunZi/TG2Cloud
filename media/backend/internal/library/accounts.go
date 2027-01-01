package library

import (
	"context"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"errors"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const memberSchema = `
CREATE TABLE members(
 name TEXT PRIMARY KEY CHECK(name!='admin'),
 role TEXT NOT NULL CHECK(role IN ('viewer','editor','disabled')),
 salt BLOB NOT NULL, digest BLOB NOT NULL, revision INTEGER NOT NULL DEFAULT 1
);
PRAGMA user_version=5;`

type identity struct {
	Name, Role string
	Revision   int
}

func (u identity) CanEdit() bool { return u.Role == "admin" || u.Role == "editor" }

type userKey struct{}

func principal(r *http.Request) identity { u, _ := r.Context().Value(userKey{}).(identity); return u }
func asUser(r *http.Request, u identity) *http.Request {
	return r.WithContext(context.WithValue(r.Context(), userKey{}, u))
}
func restricted(owner bool, fn http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		u := principal(r)
		if !u.CanEdit() || owner && u.Role != "admin" {
			http.Error(w, "没有操作权限", 403)
			return
		}
		fn(w, r)
	}
}
func sameSite(r *http.Request) bool {
	scheme := "http://"
	// Media's dedicated Nginx terminates TLS and forwards only to the loopback
	// listener.  Trust the scheme marker only on that private hop.  A request
	// reaching the backend from any other address cannot manufacture HTTPS
	// semantics by adding a forwarding header.
	if r.TLS != nil || isLoopback(r) && strings.EqualFold(r.Header.Get("X-Forwarded-Proto"), "https") {
		scheme = "https://"
	}
	site := r.Header.Get("Sec-Fetch-Site")
	origin := r.Header.Get("Origin")
	if origin != "" && origin != "null" && origin != scheme+r.Host {
		return false
	}
	return site == "same-origin" || site == "" && origin == scheme+r.Host
}

var validUser = regexp.MustCompile(`^[a-z][a-z0-9_-]{2,31}$`)

func derive(password string, salt []byte) []byte {
	key, err := pbkdf2.Key(sha256.New, password, salt, 600000, 32)
	if err != nil {
		panic(err)
	} // fixed valid parameters
	return key
}

func (l *Library) accounts(w http.ResponseWriter, r *http.Request) {
	rows, err := l.db.QueryContext(r.Context(), "SELECT name,role,revision FROM members ORDER BY name")
	if err != nil {
		unavailable(w)
		return
	}
	defer rows.Close()
	p := listing{Accounts: true, Saved: r.URL.Query().Get("saved") == "1"}
	for rows.Next() {
		var u identity
		if rows.Scan(&u.Name, &u.Role, &u.Revision) != nil {
			unavailable(w)
			return
		}
		p.Members = append(p.Members, u)
	}
	if rows.Err() != nil {
		unavailable(w)
		return
	}
	l.render(w, r, p)
}
func readForm(w http.ResponseWriter, r *http.Request) bool {
	if !sameSite(r) {
		http.Error(w, "Forbidden", 403)
		return false
	}
	r.Body = http.MaxBytesReader(w, r.Body, 4096)
	if r.ParseForm() != nil {
		http.Error(w, "表单无效", 400)
		return false
	}
	for _, v := range r.PostForm {
		if len(v) != 1 {
			http.Error(w, "表单无效", 400)
			return false
		}
	}
	return true
}
func (l *Library) changeMember(w http.ResponseWriter, r *http.Request) {
	if !readForm(w, r) {
		return
	}
	f := r.PostForm
	name, role, password := f.Get("name"), f.Get("role"), f.Get("password")
	rev, err := strconv.Atoi(f.Get("revision"))
	if err != nil || rev < 0 || !validUser.MatchString(name) || name == "admin" ||
		(role != "viewer" && role != "editor" && role != "disabled") ||
		(rev == 0 && role == "disabled") || ((rev == 0 || password != "") && !validPassword(password)) {
		http.Error(w, "请检查账号、权限和密码，密码至少 16 字节。", 400)
		return
	}
	ctx := r.Context()
	var salt, digest []byte
	if password != "" {
		salt = make([]byte, 16)
		rand.Read(salt)
		digest = derive(password, salt)
	}
	// Atomic revision checks prevent a stale browser tab from re-enabling a member.
	query := "UPDATE members SET role=?2,salt=coalesce(?3,salt),digest=coalesce(?4,digest),revision=revision+1 WHERE name=?1 AND revision=?5"
	if rev == 0 {
		query = "INSERT INTO members(name,role,salt,digest) SELECT ?1,?2,?3,?4 WHERE ?5=0 ON CONFLICT(name) DO NOTHING"
	}
	res, err := l.db.ExecContext(ctx, query, name, role, salt, digest, rev)
	if err != nil {
		unavailable(w)
		return
	}
	if n, e := res.RowsAffected(); e != nil || n != 1 {
		http.Error(w, "账号已存在或记录已变化，请刷新。", 409)
		return
	}
	http.Redirect(w, r, "/accounts?saved=1", 303)
}
func validPassword(s string) bool      { return len(strings.TrimSpace(s)) >= 16 && len(s) <= 256 }
func validAdminPassword(s string) bool { return len(strings.TrimSpace(s)) >= 8 && len(s) <= 256 }
func (l *Library) authenticate(ctx context.Context, admin [32]byte, name, password string) (identity, error) {
	var u identity
	if !validUser.MatchString(name) {
		return u, errLogin
	}
	adminName, _ := l.adminName(ctx)
	var salt, digest []byte
	if name == adminName {
		if !validAdminPassword(password) {
			return u, errLogin
		}
		if encodedSalt, encodedDigest, configured, err := l.adminCredential(ctx); err == nil && configured {
			if subtle.ConstantTimeCompare(derive(password, encodedSalt), encodedDigest) == 1 {
				return identity{Name: name, Role: "admin"}, nil
			}
			return identity{}, errLogin
		}
		got := sha256.Sum256([]byte(password))
		if subtle.ConstantTimeCompare(got[:], admin[:]) == 1 {
			return identity{Name: name, Role: "admin"}, nil
		}
	} else {
		if !validPassword(password) {
			return u, errLogin
		}
		err := l.db.QueryRowContext(ctx, "SELECT name,role,revision,salt,digest FROM members WHERE name=?", name).Scan(&u.Name, &u.Role, &u.Revision, &salt, &digest)
		if err == nil && len(salt) == 16 && len(digest) == 32 {
			match := subtle.ConstantTimeCompare(derive(password, salt), digest)
			if match == 1 && u.Role != "disabled" {
				return u, nil
			}
			return identity{}, errLogin
		}
	}
	derive(password, make([]byte, 16))
	return identity{}, errLogin
}

var errLogin = errors.New("invalid login")

type session struct {
	user  identity
	until time.Time
}
