package library

import (
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

type setupPage struct {
	Done               bool
	Section            string
	Drives             int
	WebAccounts        int
	BotPaired          bool
	BotConfigured      bool
	AdminConfigured    bool
	AdminWebConfigured bool
	AdminName          string
	ListenerState      string
	Notice             string
}

var (
	setupDigits = regexp.MustCompile(`^[1-9][0-9]*$`)
	setupHash   = regexp.MustCompile(`^[A-Za-z0-9]+$`)
	setupToken  = regexp.MustCompile(`^[0-9]+:[A-Za-z0-9_-]+$`)
)

func (l *Library) setupComplete(ctx context.Context) (bool, error) {
	var value string
	err := l.db.QueryRowContext(ctx, "SELECT value FROM media_setup WHERE key='complete'").Scan(&value)
	if err == sql.ErrNoRows {
		return false, nil
	}
	return value == "1", err
}

// adminCredential is stored in the Media database for new deployments. Older
// deployments keep using TG2CLOUD_MEDIA_PASSWORD until an operator migrates
// them deliberately. The password itself is never persisted.
func (l *Library) adminCredential(ctx context.Context) ([]byte, []byte, bool, error) {
	var encodedSalt, encodedDigest string
	if err := l.db.QueryRowContext(ctx, "SELECT value FROM media_setup WHERE key='admin_salt'").Scan(&encodedSalt); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, nil, false, nil
		}
		return nil, nil, false, err
	}
	if err := l.db.QueryRowContext(ctx, "SELECT value FROM media_setup WHERE key='admin_digest'").Scan(&encodedDigest); err != nil {
		return nil, nil, false, err
	}
	// Values are encoded as hex to keep the setup table text-only.
	salt, err := hex.DecodeString(encodedSalt)
	if err != nil {
		return nil, nil, false, err
	}
	digest, err := hex.DecodeString(encodedDigest)
	if err != nil {
		return nil, nil, false, err
	}
	if len(salt) != 16 || len(digest) != 32 {
		return nil, nil, false, errors.New("invalid Media admin credential")
	}
	return salt, digest, true, nil
}

func (l *Library) adminConfigured(ctx context.Context) (bool, error) {
	_, _, configured, err := l.adminCredential(ctx)
	return configured || strings.TrimSpace(os.Getenv("TG2CLOUD_MEDIA_PASSWORD")) != "", err
}

func (l *Library) adminName(ctx context.Context) (string, error) {
	var name string
	err := l.db.QueryRowContext(ctx, "SELECT value FROM media_setup WHERE key='admin_name'").Scan(&name)
	if errors.Is(err, sql.ErrNoRows) {
		return "admin", nil
	}
	if err != nil {
		return "", err
	}
	if !validUser.MatchString(name) {
		return "", errors.New("invalid Media admin name")
	}
	return name, nil
}

func (l *Library) setAdminPassword(ctx context.Context, name, password string) error {
	if strings.TrimSpace(os.Getenv("TG2CLOUD_MEDIA_PASSWORD")) != "" {
		return errors.New("当前实例仍由旧版配置管理管理员密码")
	}
	if !validUser.MatchString(name) {
		return errors.New("管理员名称格式无效")
	}
	if !validAdminPassword(password) {
		return errors.New("管理员密码至少 8 位")
	}
	salt := make([]byte, 16)
	if _, err := rand.Read(salt); err != nil {
		return err
	}
	digest := derive(password, salt)
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	for key, value := range map[string]string{
		"admin_name": name,
		"admin_salt": hex.EncodeToString(salt), "admin_digest": hex.EncodeToString(digest),
	} {
		if _, err = tx.ExecContext(ctx, `INSERT INTO media_setup(key,value) VALUES(?,?)
 ON CONFLICT(key) DO UPDATE SET value=excluded.value`, key, value); err != nil {
			return err
		}
	}
	return tx.Commit()
}

func (l *Library) setupStatus(ctx context.Context, notice string) (*setupPage, error) {
	done, err := l.setupComplete(ctx)
	if err != nil {
		return nil, err
	}
	_, _, adminWebConfigured, err := l.adminCredential(ctx)
	if err != nil {
		return nil, err
	}
	adminConfigured := adminWebConfigured || strings.TrimSpace(os.Getenv("TG2CLOUD_MEDIA_PASSWORD")) != ""
	adminName, err := l.adminName(ctx)
	if err != nil {
		return nil, err
	}
	p := &setupPage{Done: done, Notice: notice, BotPaired: l.panel.snapshot().Paired, BotConfigured: l.botConfigExists(), AdminConfigured: adminConfigured, AdminWebConfigured: adminWebConfigured, AdminName: adminName, ListenerState: l.listenerState()}
	if err = l.db.QueryRowContext(ctx, "SELECT count(*) FROM drives").Scan(&p.Drives); err != nil {
		return nil, err
	}
	if err = l.db.QueryRowContext(ctx, "SELECT count(*) FROM vault WHERE account LIKE '115:%' OR account LIKE 'web115:%'").Scan(&p.WebAccounts); err != nil {
		return nil, err
	}
	return p, nil
}

func (l *Library) botConfigPath() string {
	return filepath.Join(filepath.Dir(filepath.Dir(l.files)), "bot", "config.json")
}

func (l *Library) listenerRequestPath() string {
	return filepath.Join(filepath.Dir(filepath.Dir(l.files)), "bot", "listener-login.json")
}

func (l *Library) listenerState() string {
	data, err := os.ReadFile(l.listenerRequestPath())
	if err != nil {
		return "idle"
	}
	var value struct {
		State string `json:"state"`
	}
	if json.Unmarshal(data, &value) != nil || value.State == "" {
		return "idle"
	}
	return value.State
}

func (l *Library) writeListenerRequest(value map[string]string) error {
	path := l.listenerRequestPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".listener-")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if err = tmp.Chmod(0o600); err == nil {
		data, marshalErr := json.Marshal(value)
		if marshalErr == nil {
			_, err = tmp.Write(append(data, '\n'))
		}
	}
	if closeErr := tmp.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(tmpName, path)
}

func (l *Library) botConfigExists() bool {
	info, err := os.Stat(l.botConfigPath())
	return err == nil && info.Mode().IsRegular() && info.Mode().Perm() == 0o600
}

func (l *Library) saveBotConfig(r *http.Request) error {
	if r.ParseForm() != nil {
		return http.ErrNotSupported
	}
	for _, values := range r.PostForm {
		if len(values) != 1 {
			return http.ErrNotSupported
		}
	}
	values := map[string]string{
		"api_id":    strings.TrimSpace(r.PostForm.Get("api_id")),
		"api_hash":  strings.TrimSpace(r.PostForm.Get("api_hash")),
		"bot_token": strings.TrimSpace(r.PostForm.Get("bot_token")),
		"admin_id":  strings.TrimSpace(r.PostForm.Get("admin_id")),
	}
	if !setupDigits.MatchString(values["api_id"]) || !setupHash.MatchString(values["api_hash"]) || !setupToken.MatchString(values["bot_token"]) || !setupDigits.MatchString(values["admin_id"]) {
		return http.ErrNotSupported
	}
	path := l.botConfigPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".config-")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if err = tmp.Chmod(0o600); err == nil {
		data, marshalErr := json.Marshal(values)
		if marshalErr == nil {
			_, err = tmp.Write(append(data, '\n'))
		}
	}
	if closeErr := tmp.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(tmpName, path)
}

func (l *Library) setup(w http.ResponseWriter, r *http.Request) {
	p, err := l.setupStatus(r.Context(), r.URL.Query().Get("done"))
	if err != nil {
		unavailable(w)
		return
	}
	p.Section = r.URL.Query().Get("section")
	if p.Section != "automation" && p.Section != "preview" && p.Section != "telegram" && p.Section != "frontend" && p.Section != "other" {
		p.Section = "telegram"
	}
	l.render(w, r, listing{Admin: true, Setup: p})
}

// createAdminAction is reachable only from the unauthenticated root while no
// administrator exists. All later setup writes go through the session gate.
func (l *Library) createAdminAction(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost || !sameSite(r) || r.ParseForm() != nil {
		http.Error(w, "无效的管理员设置操作", http.StatusBadRequest)
		return
	}
	for _, values := range r.PostForm {
		if len(values) != 1 {
			http.Error(w, "无效的管理员设置操作", http.StatusBadRequest)
			return
		}
	}
	if configured, err := l.adminConfigured(r.Context()); err != nil {
		unavailable(w)
		return
	} else if configured {
		http.Redirect(w, r, "/login", http.StatusSeeOther)
		return
	}
	name := strings.TrimSpace(r.PostForm.Get("name"))
	password := r.PostForm.Get("password")
	if password != r.PostForm.Get("confirm") {
		http.Error(w, "两次密码不一致", http.StatusBadRequest)
		return
	}
	if err := l.setAdminPassword(r.Context(), name, password); err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	http.Redirect(w, r, "/login?message="+url.QueryEscape("管理员已创建，请登录"), http.StatusSeeOther)
}

func (l *Library) setupAction(w http.ResponseWriter, r *http.Request) {
	if !sameSite(r) || r.ParseForm() != nil {
		http.Error(w, "无效的首次设置操作", http.StatusBadRequest)
		return
	}
	for _, values := range r.PostForm {
		if len(values) != 1 {
			http.Error(w, "无效的首次设置操作", http.StatusBadRequest)
			return
		}
	}
	action := r.PostForm.Get("action")
	if action != "admin" {
		configured, err := l.adminConfigured(r.Context())
		if err != nil {
			unavailable(w)
			return
		}
		if !configured {
			http.Error(w, "请先保存管理员密码", http.StatusForbidden)
			return
		}
	}
	if action == "bot" {
		if err := l.saveBotConfig(r); err != nil {
			http.Error(w, "Bot 配置格式无效或保存失败", http.StatusBadRequest)
			return
		}
		http.Redirect(w, r, "/setup?done=Bot 配置已保存", http.StatusSeeOther)
		return
	}
	if action == "admin" {
		name, _ := l.adminName(r.Context())
		if raw := strings.TrimSpace(r.PostForm.Get("name")); raw != "" {
			name = raw
		}
		password := r.PostForm.Get("password")
		if password != r.PostForm.Get("confirm") {
			http.Error(w, "两次管理员密码不一致", http.StatusBadRequest)
			return
		}
		if err := l.setAdminPassword(r.Context(), name, password); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		http.Redirect(w, r, "/setup?done=管理员密码已保存", http.StatusSeeOther)
		return
	}
	if strings.HasPrefix(action, "listener_") {
		if action == "listener_cancel" {
			if err := l.writeListenerRequest(map[string]string{"state": "cancelled"}); err != nil {
				http.Error(w, "监听授权状态保存失败", http.StatusBadRequest)
				return
			}
			http.Redirect(w, r, "/setup?done=监听授权已取消", http.StatusSeeOther)
			return
		}
		if action == "listener_start" {
			phone := strings.TrimSpace(r.PostForm.Get("phone"))
			if !regexp.MustCompile(`^\+?[0-9]{5,18}$`).MatchString(phone) {
				http.Error(w, "手机号格式无效", http.StatusBadRequest)
				return
			}
			if err := l.writeListenerRequest(map[string]string{"state": "requested", "phone": phone}); err != nil {
				http.Error(w, "监听授权状态保存失败", http.StatusBadRequest)
				return
			}
			http.Redirect(w, r, "/setup?done=等待 Telegram 验证码", http.StatusSeeOther)
			return
		}
		if action == "listener_code" {
			code := strings.TrimSpace(r.PostForm.Get("code"))
			if !regexp.MustCompile(`^[0-9]{4,8}$`).MatchString(code) {
				http.Error(w, "验证码格式无效", http.StatusBadRequest)
				return
			}
			if err := l.writeListenerRequest(map[string]string{"state": "code_required", "code": code}); err != nil {
				http.Error(w, "监听授权状态保存失败", http.StatusBadRequest)
				return
			}
			http.Redirect(w, r, "/setup?done=验证码已提交", http.StatusSeeOther)
			return
		}
		if action == "listener_password" {
			password := r.PostForm.Get("password")
			if len(password) < 1 || len(password) > 256 {
				http.Error(w, "两步验证密码格式无效", http.StatusBadRequest)
				return
			}
			if err := l.writeListenerRequest(map[string]string{"state": "password_required", "password": password}); err != nil {
				http.Error(w, "监听授权状态保存失败", http.StatusBadRequest)
				return
			}
			http.Redirect(w, r, "/setup?done=两步验证已提交", http.StatusSeeOther)
			return
		}
	}
	if r.PostForm.Get("action") != "complete" {
		http.Error(w, "无效的首次设置操作", http.StatusBadRequest)
		return
	}
	if _, err := l.db.ExecContext(r.Context(), "INSERT OR REPLACE INTO media_setup(key,value) VALUES('complete','1')"); err != nil {
		unavailable(w)
		return
	}
	http.Redirect(w, r, "/admin?done=首次设置已完成", http.StatusSeeOther)
}
