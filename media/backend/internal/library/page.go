package library

import (
	"bytes"
	"crypto/rand"
	"database/sql"
	_ "embed"
	"fmt"
	"html/template"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

type listing struct {
	Summary                  bool          `json:"-"`
	AdminNonce               string        `json:"-"`
	FromAdmin                bool          `json:"-"`
	PreviousVideo, NextVideo string        `json:"-"`
	DirectCapable            bool          `json:"-"`
	Control                  *dashboard    `json:"-"`
	Overview                 *dashboard    `json:"-"`
	Mount                    string        `json:"mount,omitempty"`
	Sources                  []string      `json:"-"`
	Mounts                   *mountPage    `json:"-"`
	Return                   string        `json:"-"`
	Telegram                 *telegramPage `json:"-"`
	Tasks                    bool          `json:"-"`
	TaskNonce                string        `json:"-"`
	View                     string        `json:"view,omitempty"`
	Organize                 bool          `json:"-"`
	Spotlight                *Video        `json:"-"`
	PreviewNonce             string        `json:"-"`
	Drives                   *drivePage    `json:"-"`
	User                     identity      `json:"-"`
	Public                   bool          `json:"-"`
	Accounts                 bool          `json:"-"`
	Setup                    *setupPage    `json:"-"`
	Members                  []identity    `json:"-"`
	Login                    bool          `json:"-"`
	Onboarding               bool          `json:"-"`
	Message                  string        `json:"-"`
	Items                    []Video       `json:"items"`
	Query                    string        `json:"query"`
	Prev                     int           `json:"previous"`
	Next                     int           `json:"next"`
	Current                  *Video        `json:"-"`
	Category                 string        `json:"category"`
	Sort                     string        `json:"sort"`
	Admin                    bool          `json:"-"`
	Management               bool          `json:"-"`
	Edit                     bool          `json:"-"`
	Total                    int           `json:"-"`
	Categories               []category    `json:"-"`
	Status                   Status        `json:"-"`
	Saved                    bool          `json:"-"`
	Delayed                  []delay       `json:"-"`
}

func (p listing) Link(path, category string, page int) string {
	v := url.Values{}
	if (p.Admin || p.FromAdmin) && strings.HasPrefix(path, "/watch/") {
		v.Set("from", "admin")
	}
	if p.Mount != "" {
		v.Set("mount", p.Mount)
	}
	if p.View != "" {
		v.Set("view", p.View)
	}
	if p.Query != "" {
		v.Set("q", p.Query)
	}
	if category != "" {
		v.Set("category", category)
	}
	if p.Sort != "" {
		v.Set("sort", p.Sort)
	}
	if page > 1 {
		v.Set("page", strconv.Itoa(page))
	}
	if path == "/admin" && p.VideoAdmin() && len(v) == 0 {
		v.Set("library", "1")
	}
	if len(v) == 0 {
		return path
	}
	return path + "?" + v.Encode()
}
func (p listing) VideoAdmin() bool {
	return p.Admin && !p.Summary && !p.Tasks && !p.Accounts && !p.Organize &&
		p.Control == nil && p.Setup == nil && p.Mounts == nil && p.Telegram == nil && p.Drives == nil
}
func (p listing) Page() int { return p.Prev + 1 }
func (p listing) Base() string {
	if p.Admin {
		return "/admin"
	}
	return "/"
}

//go:embed admin.html
var adminMarkup string

//go:embed admin-icon.png
var adminIcon []byte

//go:embed library.html
var markup string

//go:embed drives.html
var driveMarkup string

//go:embed tasks.html
var taskMarkup string

//go:embed telegram.html
var telegramMarkup string

//go:embed mounts.html
var mountMarkup string

//go:embed control.html
var controlMarkup string

//go:embed chrome.html
var chromeMarkup string

//go:embed setup.html
var setupMarkup string

//go:embed onboarding.html
var onboardingMarkup string

var layout = template.Must(template.New("library").Funcs(template.FuncMap{
	"archiveCount": func(states map[string]int) int { return states["remote"] + states["kept"] },
	"webAccount":   webAccount,
	"accountLabel": func(id string) string {
		if webAccount(id) {
			return "115 网页 · " + id[len("web115:"):]
		}
		if len(id) > 4 && id[:4] == "115:" {
			return "开放平台 · " + id[4:]
		}
		return id
	},
	"folderSelected": func(targets []target, folder string) bool {
		for _, item := range targets {
			if item.Folder == folder {
				return true
			}
		}
		return false
	},
	"folderTargetName": func(targets []target, folder string) string {
		for _, item := range targets {
			if item.Folder == folder {
				return item.Name
			}
		}
		return ""
	},
	"date": func(t int64) string { return time.Unix(t, 0).Format("2006.01.02") },
	"state": func(s string) string {
		return map[string]string{"mounted": "挂载视频", "local": "本地", "queued": "排队中", "waiting": "等待归档", "verify": "待核验", "cleanup": "等待清理", "kept": "本地与网盘", "remote": "网盘", "conflict": "需核对", "failed": "归档失败"}[s]
	},
	"mode": func(s string) string {
		return map[string]string{"off": "关闭", "daily": "定时", "instant": "即时", "smart": "智能", "manual": "手动"}[s]
	},
	"duration": func(ms int64) string {
		if ms <= 0 {
			return "时长未知"
		}
		s := ms / 1000
		return fmt.Sprintf("%02d:%02d:%02d", s/3600, s/60%60, s%60)
	},
	"size": func(n int64) string {
		if n >= 1<<30 {
			return fmt.Sprintf("%.2f GiB", float64(n)/(1<<30))
		}
		return fmt.Sprintf("%.2f MiB", float64(n)/(1<<20))
	},
	"mib": func(n int64) int64 {
		if n <= 0 {
			return 0
		}
		return n / (1 << 20)
	},
	"kbps": func(n int64) int64 { return n / 1000 },
}).Parse(markup + driveMarkup + taskMarkup + telegramMarkup + mountMarkup + controlMarkup + chromeMarkup + setupMarkup + onboardingMarkup + adminMarkup))

func (l *Library) home(w http.ResponseWriter, r *http.Request) {
	if page, ok := l.page(w, r); ok {
		if !page.Admin && (page.View == "" || page.View == "mounted") {
			names, err := l.visibleMounts(r.Context())
			if err != nil {
				unavailable(w)
				return
			}
			page.Sources = names
		}
		if !page.Admin && page.View == "" && page.Query == "" && page.Category == "" && page.Prev == 0 && page.Sort == "" && len(page.Items) > 0 {
			page.Spotlight = &page.Items[0]
			v, err := readDisplay(l.db.QueryRowContext(r.Context(), "SELECT "+displayFields+personalFields+catalogFrom+"? WHERE "+viewWhere("continue")+" ORDER BY p.watched DESC,id LIMIT 1", page.User.Name))
			if err == nil {
				page.Spotlight = &v
			} else if err != sql.ErrNoRows {
				unavailable(w)
				return
			}
		}
		page.Saved = page.Admin && r.URL.Query().Get("saved") == "1"
		l.render(w, r, page)
	}
}
func (l *Library) watch(w http.ResponseWriter, r *http.Request) {
	if v, ok := l.display(w, r); ok {
		page, valid := l.page(w, r)
		if !valid {
			return
		}
		page.Current = &v
		page.FromAdmin = page.User.CanEdit() && r.URL.Query().Get("from") == "admin" && page.View == ""
		if v.State == "mounted" || v.State == "remote" || v.State == "kept" {
			err := l.db.QueryRowContext(r.Context(), `SELECT EXISTS(SELECT 1 FROM drives WHERE kind IN ('115','115web') AND name IN (
 SELECT target FROM archives WHERE video=? AND verified>0 UNION ALL
 SELECT target FROM mounts JOIN indexed_media ON mount=key WHERE video=? AND present=1 AND state!='off'))`, v.ID, v.ID).Scan(&page.DirectCapable)
			if err != nil {
				unavailable(w)
				return
			}
		}
		for i, item := range page.Items {
			if item.ID != v.ID {
				continue
			}
			if i > 0 {
				page.PreviousVideo = page.Link("/watch/"+page.Items[i-1].ID, page.Category, page.Page())
			}
			if i+1 < len(page.Items) {
				page.NextVideo = page.Link("/watch/"+page.Items[i+1].ID, page.Category, page.Page())
			}
			break
		}
		others := page.Items[:0]
		for _, item := range page.Items {
			if item.ID != v.ID {
				others = append(others, item)
			}
		}
		page.Items = others
		l.render(w, r, page)
	}
}

func (l *Library) render(w http.ResponseWriter, r *http.Request, p listing) {
	p.User = principal(r)
	p.Public = r.TLS != nil
	p.Management = p.Admin || p.Control != nil || p.Mounts != nil || p.Telegram != nil || p.Setup != nil || p.Tasks || p.Drives != nil || p.Accounts || p.Organize || p.Edit
	if !p.Onboarding && p.Setup == nil && p.Control == nil && p.Mounts == nil && p.Telegram == nil && !p.Tasks && !p.Login && !p.Accounts && p.Drives == nil && (p.Current == nil || p.Edit) {
		if err := l.categories(r.Context(), &p); err != nil {
			unavailable(w)
			return
		}
	}
	if p.VideoAdmin() && !p.Edit && p.User.Role == "admin" && r.URL.Path == "/admin" && r.URL.RawQuery == "" {
		p.Summary = true
		if len(p.Items) > 7 {
			p.Items = p.Items[:7]
		}
		var err error
		p.Status, err = l.Status(r.Context())
		if err == nil {
			p.Delayed, err = l.delays(r.Context())
		}
		if err == nil {
			p.Overview, err = l.overview(r.Context())
		}
		if err != nil {
			unavailable(w)
			return
		}
	}
	if p.Management || (!p.Login && !p.Accounts && !p.Admin && p.Drives == nil) {
		nonce := rand.Text()
		if p.Management {
			p.AdminNonce = nonce
		}
		if p.Tasks {
			p.TaskNonce = nonce
		} else if !p.Management {
			p.PreviewNonce = nonce
		}
		const key = "Content-Security-Policy"
		w.Header().Set(key, w.Header().Get(key)+"; connect-src 'self'; script-src 'nonce-"+nonce+"'")
	}
	var buf bytes.Buffer
	if err := layout.Execute(&buf, p); err != nil {
		unavailable(w)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_, _ = buf.WriteTo(w)
}
