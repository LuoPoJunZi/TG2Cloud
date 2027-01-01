package library

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"math"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/drivelogin"
	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

type target struct {
	Drive
	Label, Auth                          string
	Checked, Result, LastScan, ScanError string
	Used, Available                      sql.NullInt64
}

func (l *Library) probeTarget(ctx context.Context, name string) error {
	var d Drive
	if err := l.db.QueryRowContext(ctx, "SELECT name,kind,folder,readonly FROM drives WHERE name=?", name).Scan(&d.Name, &d.Kind, &d.Folder, &d.ReadOnly); err != nil {
		return err
	}
	var q driveQuota
	var err error
	if d.Kind == "webdav" {
		var r remote
		r, err = l.connect(ctx, d)
		if err == nil {
			err = r.checkQuota(ctx, &q)
		}
	} else {
		err = l.CheckDrive(ctx, name)
	}
	result := "正常"
	switch classifyHTTP(err) {
	case nil:
	case errAuth:
		result = "请检查授权与目录权限"
	case errLimited:
		result = "网盘限流"
	default:
		result = "连接失败"
	}
	save, cancel := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Second)
	defer cancel()
	_, saveErr := l.db.ExecContext(save, `INSERT OR REPLACE INTO checks SELECT name,unixepoch(),?,?,? FROM drives WHERE name=? AND folder=? AND kind=?`, result, q.used, q.available, d.Name, d.Folder, d.Kind)
	if err != nil {
		return err
	}
	return saveErr
}

type drivePage struct {
	From, CurrentName                 string
	FromOffset                        int
	Nonce                             string
	Auto, Web                         bool
	Message, Session, Account, Parent string
	Accounts                          map[string]string
	Targets                           []target
	Folders                           []p115.Folder
	Next, Offset                      int
	Policy                            Policy
	CoverBytes, PreviewBytes          int64
	MediaBytes                        int64
	AvailableBytes                    int64
}
type loginFlow struct {
	expected string
	manager  *drivelogin.Manager
	session  drivelogin.Session
	owner    [32]byte
}

func (p drivePage) BudgetGiB() string {
	return strconv.FormatFloat(float64(p.Policy.Budget)/(1<<30), 'f', -1, 64)
}

func ownerKey(r *http.Request) [32]byte {
	if c, e := r.Cookie(sessionName); e == nil {
		return sha256.Sum256([]byte(c.Value))
	}
	return sha256.Sum256([]byte(r.Header.Get("Authorization")))
}

func (l *Library) driveRoutes(mux *http.ServeMux) {
	var mu sync.Mutex
	flows := map[string]loginFlow{}
	lookup := func(r *http.Request, id string, remove bool) (loginFlow, bool) {
		mu.Lock()
		defer mu.Unlock()
		f, ok := flows[id]
		if !ok || f.owner != ownerKey(r) || time.Now().After(f.session.ExpiresAt) {
			return loginFlow{}, false
		}
		if remove {
			delete(flows, id)
			f.manager.Cancel(id)
		}
		return f, true
	}
	mux.HandleFunc("GET /drives/qr/{id}", restricted(true, func(w http.ResponseWriter, r *http.Request) {
		f, ok := lookup(r, r.PathValue("id"), false)
		if !ok {
			http.NotFound(w, r)
			return
		}
		png, err := base64.StdEncoding.DecodeString(strings.TrimPrefix(f.session.QRImageDataURL, "data:image/png;base64,"))
		if err != nil {
			unavailable(w)
			return
		}
		w.Header().Set("Content-Type", "image/png")
		w.Write(png)
	}))
	mux.HandleFunc("GET /drives", restricted(true, func(w http.ResponseWriter, r *http.Request) { l.showDrives(w, r, drivePage{}) }))
	mux.HandleFunc("POST /drives", restricted(true, func(w http.ResponseWriter, r *http.Request) {
		if !readForm(w, r) {
			return
		}
		v := r.PostForm.Get
		ctx, cancel := context.WithTimeout(r.Context(), 45*time.Second)
		defer cancel()
		p := drivePage{}
		action := v("action")
		switch action {
		case "start", "web":
			app := strings.TrimSpace(v("app"))
			expected := v("account")
			if expected != "" && (!webAccount(expected) || action != "web") {
				p.Message = "请选择正确的登录方式。"
				break
			}
			m := drivelogin.New(map[string]drivelogin.Provider{
				"start": func(c context.Context) (drivelogin.Challenge, error) { return p115.Start(c, l.transport, app) },
				"web":   func(c context.Context) (drivelogin.Challenge, error) { return p115.StartWeb(c, l.transport) },
			})
			s, e := m.Start(ctx, action)
			if e != nil {
				p.Message = "无法获取二维码，请检查 115 AppID 和网络。"
				if action == "web" {
					p.Message = "无法获取 115 登录二维码，请稍后再试。"
				}
				break
			}
			mu.Lock()
			for id, f := range flows {
				if f.owner == ownerKey(r) || time.Now().After(f.session.ExpiresAt) {
					delete(flows, id)
				}
			}
			if len(flows) < 16 {
				flows[s.ID] = loginFlow{expected: expected, manager: m, session: s, owner: ownerKey(r)}
				p.Session = s.ID
				p.Auto = true
			} else {
				p.Message = "扫码会话过多，请稍后重试。"
			}
			mu.Unlock()
		case "poll", "cancel":
			id := v("session")
			f, ok := lookup(r, id, action == "cancel")
			if !ok {
				p.Message = "二维码已过期，请重新生成。"
				break
			}
			if action == "cancel" {
				break
			}
			result, e := f.manager.Poll(ctx, id)
			if e != nil || result.State == drivelogin.Waiting || result.State == drivelogin.Scanned {
				p.Session = id
				p.Auto = e == nil
				p.Message = "等待扫码，请稍后再检查。"
				if e != nil {
					p.Message = "连接暂时失败，请重试。"
				} else if result.State == drivelogin.Scanned {
					p.Message = "已扫码，请在手机上确认授权。"
				}
				break
			}
			if result.State != drivelogin.Success {
				lookup(r, id, true)
				p.Message = "授权已失效或取消，请重新扫码。"
				break
			}
			var c credential
			var expires int64
			var account, uid string
			if f.session.Kind == "web" {
				c.Cookie = result.Credentials["cookie"]
				uid, e = p115.WebAccount(ctx, l.transport, c.Cookie)
				account = "web115:" + uid
				if e == nil && (uid != result.Credentials["uid"] || f.expected != "" && f.expected != account) {
					lookup(r, id, true)
					p.Message = "扫码账号不匹配，原绑定未改变。"
					break
				}
			} else {
				c = credential{Access: result.Credentials["access"], Refresh: result.Credentials["refresh"]}
				expires, _ = strconv.ParseInt(result.Credentials["expires"], 10, 64)
				uid, e = p115.Account(ctx, l.transport, c.Access)
				account = "115:" + uid
			}
			if e != nil {
				p.Session = id
				p.Message = "无法核对账号，请检查用户信息权限后重试。"
				break
			}
			if _, ok = lookup(r, id, true); !ok {
				p.Message = "会话已结束。"
				break
			}
			if l.bind(ctx, Drive{}, account, "", c, expires) != nil {
				p.Message = "授权保存失败，请检查数据目录和密钥。"
				break
			}
			p.Message = "115 授权已保存。请选择上传目录。"
			if msg := l.browseDrive(ctx, &p, account, "0", 0); msg != "" {
				p.Message = "授权已保存。" + msg
			}
		default:
			p.Message = l.changeDrive(ctx, r, &p)
		}
		l.showDrives(w, r, p)
	}))
}

func (l *Library) noteWebFailure(ctx context.Context, id string, c credential, err error) {
	if err == p115.ErrReauthorize {
		// A response from an older session must not invalidate a new login.
		_, _ = l.db.ExecContext(ctx, "UPDATE vault SET retry=-1 WHERE account=? AND sealed=?", id, c.sealed)
	}
}
func (l *Library) browseDrive(ctx context.Context, p *drivePage, id, parent string, offset int) string {
	if !strings.HasPrefix(id, "115:") && !webAccount(id) {
		return "请选择 115 账号。"
	}
	c, e := l.unlock(ctx, id)
	if e != nil {
		return "授权不可用，请核对授权状态。"
	}
	var folders []p115.Folder
	var next int
	p.Web = webAccount(id)
	if p.Web {
		folders, next, e = p115.WebFolders(ctx, l.transport, c.Cookie, parent, offset)
		l.noteWebFailure(ctx, id, c, e)
		if e == p115.ErrReauthorize {
			return "网页登录已失效，请重新扫码。"
		}
	} else {
		folders, next, e = p115.Folders(ctx, managed115{l.transport, l, id}, c.Access, parent, offset)
	}
	if e != nil {
		return "无法读取目录，请检查权限。"
	}
	p.Account, p.Parent, p.Folders, p.Next = id, parent, folders, next
	p.Offset = offset
	return ""
}

func (l *Library) changeDrive(ctx context.Context, r *http.Request, p *drivePage) string {
	v := r.PostForm.Get
	name := strings.ToUpper(strings.TrimSpace(v("name")))
	id := v("account")
	if v("action") == "select" && name == "" {
		name = automaticDriveAlias(v("folder"))
	}
	switch v("action") {
	case "mkdir":
		if !webAccount(id) {
			return "请选择网页登录的 115 账号。"
		}
		c, e := l.unlock(ctx, id)
		if e != nil {
			return "请重新扫码。"
		}
		parent := v("parent")
		f, e := p115.WebCreate(ctx, l.transport, c.Cookie, parent, strings.TrimSpace(v("title")))
		l.noteWebFailure(ctx, id, c, e)
		if e == p115.ErrReauthorize {
			return "网页登录已失效，请重新扫码。"
		}
		if e != nil && e != p115.ErrUncertain {
			return "创建未确认，请刷新目录核对。"
		}
		// Never replay mkdir on a lost response. Display the actual matching
		// page, but leave selection to the owner even if the name existed.
		for page, offset := 0, 0; page < 10; page++ {
			if msg := l.browseDrive(ctx, p, id, parent, offset); msg != "" {
				return "创建未确认。" + msg
			}
			for _, folder := range p.Folders {
				if folder.Name != f.Name {
					continue
				}
				if f.ID == "" {
					return "已找到同名目录「" + folder.Name + "」，请核对后选择。"
				}
				if f.ID == folder.ID {
					return "已创建目录「" + folder.Name + "」，请选择对应目录。"
				}
			}
			if p.Next <= offset {
				break
			}
			offset = p.Next
		}
		return "创建未确认，请刷新原目录核对后再操作。"
	case "browse", "select":
		offset, e := strconv.Atoi(v("offset"))
		if e != nil || offset < 0 {
			return "分页无效。"
		}
		msg := l.browseDrive(ctx, p, id, v("parent"), offset)
		if msg == "" && v("action") == "browse" && p.Parent != "0" && (v("from") == "0" || cid.MatchString(v("from"))) {
			if fromOffset, err := strconv.Atoi(v("fromOffset")); err == nil && fromOffset >= 0 {
				// Navigation hints only. Saving always re-reads the parent and checks the ID.
				p.From, p.FromOffset, p.CurrentName = v("from"), fromOffset, v("currentName")
			}
		}
		if msg != "" || v("action") == "browse" {
			return msg
		}
		for _, folder := range p.Folders {
			if folder.ID != v("folder") {
				continue
			}
			d := Drive{name, "115", folder.ID, v("readonly") == "on"}
			if p.Web {
				d.Kind = "115web"
			}
			if d.validate() != nil {
				return "请输入英文开头的目标名称，仅支持字母、数字和下划线。"
			}
			tx, e := l.db.BeginTx(ctx, nil)
			if e != nil {
				return "数据库忙，请重试。"
			}
			defer tx.Rollback()
			if _, e = tx.Exec("INSERT INTO drives VALUES(?,?,?,?)", name, d.Kind, d.Folder, d.ReadOnly); e != nil {
				return "目标名称已使用或无法保存。"
			}
			res, e := tx.Exec("INSERT INTO bindings SELECT ?,account,? FROM vault WHERE account=? AND retry>=0", name, folder.Name, id)
			if e != nil {
				return "无法关联账号。"
			}
			if n, _ := res.RowsAffected(); n != 1 || tx.Commit() != nil {
				return "账号已变更，请重试。"
			}
			p.Account = ""
			if p.Web {
				if d.ReadOnly {
					return "目录已绑定为只读。"
				}
				return "上传目录已绑定。请在归档设置中选择目标。"
			}
			return "目录已添加，请在归档设置中选择目标。"
		}
		return "目录已变更，请重新选择。"
	case "dav":
		d := Drive{name, "webdav", strings.TrimRight(strings.TrimSpace(v("folder")), "/"), v("readonly") == "on"}
		c := credential{Access: v("user"), Refresh: v("password")}
		if !strings.HasPrefix(d.Folder, "https://") || c.Access == "" || c.Refresh == "" {
			return "请填写 HTTPS 子目录、账号和密码。"
		}
		remote, e := l.makeRemote(d, c)
		if e != nil || remote.check(ctx) != nil {
			return "WebDAV 目录检查失败，请核对地址、权限和账号。"
		}
		if l.bind(ctx, d, "dav:"+name, d.Folder, c, 0) != nil {
			return "保存失败。已有目标仅可更新相同目录和权限的凭据。"
		}
		return "WebDAV 已保存。"
	case "check":
		if l.probeTarget(ctx, name) != nil {
			return "连接失败，请检查授权和目录。"
		}
		return "目录读取成功，未写入文件。"
	case "remove":
		if v("confirm") != "on" || l.RemoveDrive(ctx, name) != nil {
			return "请先确认。正在使用或已有归档的目录不能移除。"
		}
		return "已移除目标，网盘文件未变更。"
	case "unselect":
		if name == "" || l.RemoveDrive(ctx, name) != nil {
			return "当前目录正在使用或已有归档，不能取消选择。"
		}
		return "已取消选择，网盘文件未变更。"
	case "forget":
		if v("confirm") == "on" && (strings.HasPrefix(id, "115:") || webAccount(id)) {
			res, e := l.db.ExecContext(ctx, "DELETE FROM vault WHERE account=? AND NOT EXISTS(SELECT 1 FROM bindings WHERE account=?)", id, id)
			if e == nil {
				if n, _ := res.RowsAffected(); n == 1 {
					return "已移除本机授权。"
				}
			}
		}
		return "请先确认并移除该账号下的目标。"
	case "policy":
		gib, e := strconv.ParseFloat(v("budget"), 64)
		if e != nil || math.IsNaN(gib) || gib < 0 || gib > 1<<25 || l.Configure(ctx, Policy{v("target"), v("mode"), v("at"), int64(math.Round(gib * (1 << 30))), v("release") == "on"}) != nil {
			return "请检查可写目标和时间。智能模式需要正预算并允许释放。"
		}
		return "设置已保存，仅新任务采用新目标和释放选项。"
	}
	return "操作无效。"
}

// A directory row can be selected directly from the browser. Keep the target
// alias deterministic so the operator does not have to invent a second name
// for a folder that already has a stable remote ID.
func automaticDriveAlias(folder string) string {
	folder = strings.TrimSpace(folder)
	if cid.MatchString(folder) {
		return "TG_" + folder
	}
	return "TG_FOLDER"
}

func (l *Library) showDrives(w http.ResponseWriter, r *http.Request, p drivePage) {
	ctx := r.Context()
	var err error
	p.Policy, _, _, err = policy(ctx, l.db)
	if err != nil {
		unavailable(w)
		return
	}
	p.AvailableBytes = -1
	if c, e := l.controls(ctx); e == nil {
		if c.Disk >= 0 {
			p.AvailableBytes = c.Disk
		}
	}
	if err = l.db.QueryRowContext(ctx, `SELECT coalesce(sum(bytes),0), coalesce(sum(length(cover)),0),
 coalesce((SELECT sum(coalesce(length(clip),0)+coalesce(length(sheet),0)) FROM previews),0) FROM videos`).
		Scan(&p.MediaBytes, &p.CoverBytes, &p.PreviewBytes); err != nil {
		unavailable(w)
		return
	}
	p.Accounts = map[string]string{}
	rows, err := l.db.QueryContext(ctx, "SELECT account,expires,retry FROM vault WHERE account LIKE '115:%' OR account LIKE 'web115:%'")
	if err != nil {
		unavailable(w)
		return
	}
	for rows.Next() {
		var id string
		var exp, retry int64
		if rows.Scan(&id, &exp, &retry) != nil {
			rows.Close()
			unavailable(w)
			return
		}
		state := "自动续期 · " + time.Unix(exp, 0).UTC().Format("01-02 15:04 UTC")
		if retry < 0 {
			state = "需重新扫码"
		} else if webAccount(id) {
			state = "网页登录 · 失效后重新扫码"
		} else if exp <= time.Now().Unix() {
			state = "已到期，等待续期"
		}
		p.Accounts[id] = state
	}
	if rows.Close() != nil || rows.Err() != nil {
		unavailable(w)
		return
	}
	rows, err = l.db.QueryContext(ctx, `SELECT d.name,d.kind,d.folder,d.readonly,coalesce(b.label,d.folder),coalesce(b.account,''),
 coalesce(strftime('%m-%d %H:%M UTC',c.checked,'unixepoch'),''),coalesce(c.result,'尚未检查'),c.used,c.available,
 coalesce(strftime('%m-%d %H:%M UTC',nullif(m.last_ok,0),'unixepoch'),''),coalesce(m.error,'')
 FROM drives d LEFT JOIN bindings b ON b.name=d.name LEFT JOIN checks c ON c.name=d.name LEFT JOIN mounts m ON m.target=d.name AND m.state!='off' ORDER BY d.name`)
	if err != nil {
		unavailable(w)
		return
	}
	defer rows.Close()
	for rows.Next() {
		var t target
		if rows.Scan(&t.Name, &t.Kind, &t.Folder, &t.ReadOnly, &t.Label, &t.Auth, &t.Checked, &t.Result, &t.Used, &t.Available, &t.LastScan, &t.ScanError) != nil {
			unavailable(w)
			return
		}
		p.Targets = append(p.Targets, t)
	}
	if rows.Err() != nil {
		unavailable(w)
		return
	}
	if p.Session != "" && p.Auto {
		p.Nonce = rand.Text()
		const key = "Content-Security-Policy"
		w.Header().Set(key, w.Header().Get(key)+"; script-src 'nonce-"+p.Nonce+"'")
	}
	l.render(w, r, listing{Drives: &p})
}
