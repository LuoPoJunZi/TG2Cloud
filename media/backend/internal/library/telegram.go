package library

import (
	"crypto/rand"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"
)

type telegramSource struct {
	ID, Revision, Minimum, Maximum int64
	Groups                         int
	Excluded                       []string
	Title                          string
	Enabled, Auto, Gap             bool
}
type botResult struct{ Key, Status string }
type pendingPlan struct {
	ID, Revision, Size, Expires int64
	Stamp, Title, Source        string
	Listener                    bool
}
type botSnapshot struct {
	Controls                          int
	Plans                             []pendingPlan
	Downloading                       *int `json:"downloading,omitempty"`
	Epoch                             string
	Time                              int64
	Logged, Enabled, Connected        bool
	Cooldown, Pending, Queued, Active int
	Sources                           []telegramSource
	Result                            *botResult
}
type botCommand struct {
	Stamp     string   `json:"stamp,omitempty"`
	Maximum   int64    `json:"maximum"`
	Key       string   `json:"key"`
	Epoch     string   `json:"epoch"`
	Action    string   `json:"action"`
	Reference string   `json:"reference,omitempty"`
	ID        int64    `json:"id"`
	Revision  int64    `json:"revision"`
	Minimum   int64    `json:"minimum"`
	Exclude   []string `json:"exclude"`
}
type botReply struct {
	Origin  string      `json:"origin"`
	Command *botCommand `json:"command,omitempty"`
}
type botPanel struct {
	sync.Mutex
	paired   bool
	origin   string
	latest   botSnapshot
	pending  *botCommand
	deadline time.Time
	sent     bool
	message  string
	seen     map[string]int64
}
type telegramPage struct {
	botSnapshot
	Paired, Online, Busy bool
	Notice               string
	Receipts, Unique     int
	Recent               []recentImport
}
type recentImport struct{ ID, Title, Source, State string }

func (l *Library) SetMediaHTTPS(authority string) {
	l.panel.Lock()
	defer l.panel.Unlock()
	l.panel.origin = "https://" + authority
}

func (b *botPanel) expire(now time.Time) {
	if b.pending != nil && now.After(b.deadline) {
		b.pending = nil
		b.message = "操作未确认，请刷新核对，不会自动重复执行。"
	}
}

func (b *botPanel) accept(nonce string, stamp int64) bool {
	b.Lock()
	defer b.Unlock()
	now := time.Now()
	if stamp < now.Unix()-15 || stamp > now.Unix()+15 {
		return false
	}
	if b.seen == nil {
		b.seen = make(map[string]int64)
	}
	for n, expiry := range b.seen {
		if expiry < now.Unix() {
			delete(b.seen, n)
		}
	}
	if _, ok := b.seen[nonce]; ok {
		return false
	}
	b.seen[nonce] = stamp + 15
	return true
}

func (b *botPanel) sync(nonce string, body []byte) (botReply, bool) {
	var s botSnapshot
	if json.Unmarshal(body, &s) != nil || len(s.Epoch) != 32 || len(s.Sources) > 32 || len(s.Plans) > 12 || !b.accept(nonce, s.Time) {
		return botReply{}, false
	}
	b.Lock()
	defer b.Unlock()
	// A delayed poll must not replace the current panel or consume its command.
	if s.Time < b.latest.Time {
		return botReply{}, false
	}
	now := time.Now()
	b.expire(now)
	b.latest = s
	reply := botReply{Origin: b.origin}
	if b.pending != nil {
		switch {
		case b.sent && s.Result != nil && s.Result.Key == b.pending.Key:
			b.message = map[string]string{
				"queued":    "计划已进入 Bot 下载队列，入库结果见最近入库。",
				"duplicate": "文件已登记，沿用原任务。",
				"ignored":   "已忽略本次计划，未删除原文件。",
				"ok":        "Bot 已执行，已更新监听状态。",
				"added":     "来源已添加，默认暂停。请先核对规则和入库模式。",
				"access":    "来源不可访问，请检查成员权限、登录状态和 Telegram 限流。",
				"invalid":   "未执行，请检查来源是否重复、规则或连接状态。",
				"stale":     "来源或账号已变化，请刷新后再操作。",
			}[s.Result.Status]
			if b.message == "" {
				b.message = "操作结果未确认，请刷新核对。"
			}
			b.pending = nil
		case b.pending.Epoch != s.Epoch:
			b.pending = nil
			b.message = "监听账号或进程已变化，请重新核对。"
		case !b.sent:
			cmd := *b.pending
			reply.Command = &cmd
			b.pending.Reference = ""
			b.sent = true
			b.deadline = now.Add(time.Minute)
		}
	}
	return reply, true
}

func (b *botPanel) snapshot() telegramPage {
	b.Lock()
	defer b.Unlock()
	b.expire(time.Now())
	return telegramPage{botSnapshot: b.latest, Paired: b.paired, Online: b.paired && time.Now().Unix()-b.latest.Time <= 20, Busy: b.pending != nil, Notice: b.message}
}

// Adapted from nianzhibai/91 backend/internal/catalog/telegram_stats.go
// at 2aeceecb168892596025fbfe17f2dfb5de2bddb0. MIT, Copyright (c) 2026
// nianzhibai. See ../drivelogin/LICENSE. Count receipts separately from videos.
func (l *Library) telegram(w http.ResponseWriter, r *http.Request) {
	p := l.panel.snapshot()
	ctx := r.Context()
	if l.db.QueryRowContext(ctx, "SELECT count(*),count(DISTINCT video) FROM handoffs").Scan(&p.Receipts, &p.Unique) != nil {
		unavailable(w)
		return
	}
	rows, err := l.db.QueryContext(ctx, `SELECT h.video,c.title,h.source,
 CASE WHEN p.video IS NOT NULL THEN 'paused' WHEN a.error<>'' THEN 'error' ELSE c.state END
 FROM handoffs h JOIN catalog c ON c.id=h.video LEFT JOIN archives a ON a.video=c.id
 LEFT JOIN archive_pauses p ON p.video=c.id ORDER BY h.rowid DESC LIMIT 8`)
	if err != nil {
		unavailable(w)
		return
	}
	defer rows.Close()
	for rows.Next() {
		var row recentImport
		if rows.Scan(&row.ID, &row.Title, &row.Source, &row.State) != nil {
			unavailable(w)
			return
		}
		p.Recent = append(p.Recent, row)
	}
	if rows.Err() != nil {
		unavailable(w)
		return
	}
	if p.Busy {
		w.Header().Set("Refresh", "3; url=/telegram")
	}
	l.render(w, r, listing{Admin: true, Telegram: &p})
}

func (l *Library) telegramAction(w http.ResponseWriter, r *http.Request) {
	if !sameSite(r) {
		http.Error(w, "Forbidden", 403)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 32768)
	if r.ParseForm() != nil {
		http.Error(w, "表单过长或无效", 400)
		return
	}
	f := r.PostForm
	for _, values := range f {
		if len(values) != 1 {
			http.Error(w, "重复字段", 400)
			return
		}
	}
	b := &l.panel
	b.Lock()
	defer b.Unlock()
	now := time.Now()
	b.expire(now)
	s := b.latest
	planAction := f.Get("action") == "approve" || f.Get("action") == "ignore"
	if !b.paired || (!s.Logged && !planAction) || now.Unix()-s.Time > 20 || s.Epoch != f.Get("epoch") || b.pending != nil {
		http.Error(w, "Bot 未就绪、账号已变化或有操作执行中，请返回并刷新。", 409)
		return
	}
	cmd := botCommand{Action: f.Get("action"), Epoch: s.Epoch, Key: rand.Text()}
	valid := false
	switch cmd.Action {
	case "approve", "ignore":
		for _, p := range s.Plans {
			if s.Controls != 1 || p.ID <= 0 || strconv.FormatInt(p.ID, 10) != f.Get("id") || strconv.FormatInt(p.Revision, 10) != f.Get("revision") || p.Stamp != f.Get("stamp") || !validID.MatchString(p.Stamp) || p.Expires <= now.Unix() {
				continue
			}
			cmd.ID, cmd.Revision, cmd.Stamp = p.ID, p.Revision, p.Stamp
			valid = f.Get("confirm") == "yes" && (!p.Listener || s.Logged && (cmd.Action == "ignore" || s.Connected && s.Cooldown == 0))
			break
		}
	case "start":
		valid = !s.Enabled
	case "stop":
		valid = s.Enabled && f.Get("confirm") == "yes"
	case "add":
		cmd.Reference = strings.TrimSpace(f.Get("reference"))
		valid = s.Connected && s.Cooldown == 0 && len(cmd.Reference) > 0 && len(cmd.Reference) <= 512 && !strings.ContainsAny(cmd.Reference, "\r\n\x00")
	default:
		id, err := strconv.ParseInt(f.Get("id"), 10, 64)
		rev, e := strconv.ParseInt(f.Get("revision"), 10, 64)
		if err != nil || e != nil || id <= 0 {
			break
		}
		cmd.ID, cmd.Revision = id, rev
		for _, src := range s.Sources {
			if src.ID != id || src.Revision != rev {
				continue
			}
			switch cmd.Action {
			case "pause":
				valid = src.Enabled
			case "enable", "resume":
				valid = !src.Enabled && s.Connected && s.Cooldown == 0 && f.Get("confirm") == "yes"
			case "auto":
				valid = !src.Auto && f.Get("confirm") == "yes"
			case "confirm":
				valid = src.Auto
			case "exclude":
				valid = f.Has("exclude")
				for _, line := range strings.Split(f.Get("exclude"), "\n") {
					if word := strings.TrimSpace(line); word != "" {
						cmd.Exclude = append(cmd.Exclude, word)
					}
				}
				valid = valid && len(cmd.Exclude) <= 20
			case "minimum":
				cmd.Minimum, err = strconv.ParseInt(f.Get("minimum"), 10, 64)
				valid = err == nil && cmd.Minimum >= 0 && cmd.Minimum <= 100*1024*1024 && (src.Maximum == 0 || cmd.Minimum<<20 <= src.Maximum)
			case "maximum":
				cmd.Maximum, err = strconv.ParseInt(f.Get("maximum"), 10, 64)
				valid = s.Controls == 1 && err == nil && cmd.Maximum >= 0 && cmd.Maximum <= 100*1024*1024 && (cmd.Maximum == 0 || cmd.Maximum<<20 >= src.Minimum)
			}
		}
	}
	if !valid {
		http.Error(w, "操作无效或来源已变化，请返回刷新并确认设置。", 409)
		return
	}
	b.pending = &cmd
	b.sent = false
	b.deadline = now.Add(15 * time.Second)
	b.message = ""
	http.Redirect(w, r, "/telegram", 303)
}
