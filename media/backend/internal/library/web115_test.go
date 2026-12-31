package library

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

// Synthetic upstream only; browser tests use the same local fixture.
type webFixture struct {
	t                  *testing.T
	uid                string
	status             int
	invalid, temporary bool
	exchanges, creates int
	mkdirCase          string
}

func (f *webFixture) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Scheme != "https" || r.Header.Get("Authorization") != "" || r.URL.Query().Has("client_id") {
		f.t.Error("unexpected credential or endpoint")
	}
	cookie := r.Header.Get("Cookie")
	if r.URL.Host == "webapi.115.com" || r.URL.Host == "my.115.com" {
		if !strings.Contains(cookie, "UID="+f.uid+"_test;") || !strings.Contains(cookie, "KID=private-kid") {
			f.t.Error("wrong cookie account")
		}
	} else if cookie != "" {
		f.t.Error("unexpected cookie")
	}
	var body string
	switch r.URL.Host + r.URL.Path {
	case "qrcodeapi.115.com/api/1.0/web/1.0/token":
		body = `{"state":1,"data":{"uid":"private-id","time":100,"sign":"private-sign","qrcode":"private-test-only"}}`
	case "qrcodeapi.115.com/get/status/":
		if r.URL.Query().Get("sign") != "private-sign" {
			f.t.Error("missing QR signature")
		}
		body = fmt.Sprintf(`{"state":1,"data":{"status":%d}}`, f.status)
	case "passportapi.115.com/app/1.0/web/1.0/login/qrcode":
		f.exchanges++
		if f.status != 2 || r.Method != "POST" || r.FormValue("app") != "web" || r.FormValue("account") != "private-id" {
			f.t.Error("unsafe exchange")
		}
		body = fmt.Sprintf(`{"state":1,"data":{"user_id":%s,"cookie":{"UID":"%s_test","CID":"private-cid","SEID":"private-session","KID":"private-kid"}}}`, f.uid, f.uid)
	case "my.115.com/":
		body = fmt.Sprintf(`{"state":true,"data":{"user_id":"%s"}}`, f.uid)
	case "webapi.115.com/files":
		q := r.URL.Query()
		switch {
		case f.invalid:
			body = `{"state":false,"errno":99}`
		case f.temporary:
			body = `{"state":false,"errno":500}`
		case q.Get("cid") == "0" && q.Get("offset") == "0":
			body = `{"state":true,"cid":"0","count":3,"offset":0,"data":[{"cid":"91","pid":"0","n":"测试视频"},{"fid":"1","cid":"0","n":"not-a-folder"}]}`
		case q.Get("cid") == "0" && q.Get("offset") == "2":
			body = `{"state":true,"cid":"0","count":"3","offset":"2","data":[{"fid":"","cid":"92","pid":"0","n":"第二页目录"}]}`
		case q.Get("cid") == "91" && f.creates > 0:
			body = `{"state":true,"cid":91,"count":1,"offset":0,"data":[{"cid":"93","pid":91,"n":"新建目录"}]}`
			switch f.mkdirCase {
			case "missing":
				body = `{"state":true,"cid":91,"count":0,"offset":0,"data":[]}`
			case "later":
				if q.Get("offset") == "0" {
					body = `{"state":true,"cid":91,"count":2,"offset":0,"data":[{"cid":"94","pid":91,"n":"其他目录"}]}`
				} else {
					body = `{"state":true,"cid":91,"count":2,"offset":1,"data":[{"cid":"93","pid":91,"n":"新建目录"}]}`
				}
			}
		default:
			body = fmt.Sprintf(`{"state":true,"cid":"%s","count":0,"offset":0,"data":[]}`, q.Get("cid"))
		}
	case "webapi.115.com/files/add":
		if r.Method != "POST" || r.FormValue("pid") != "91" || r.FormValue("cname") != "新建目录" {
			f.t.Error("invalid creation")
		}
		f.creates++
		body = `{"state":true,"cid":"93"}`
		if f.mkdirCase != "" {
			body = `{"state":true}`
		}
		if f.mkdirCase == "lost" {
			return nil, fmt.Errorf("reply lost")
		}
		if f.mkdirCase == "mismatch" {
			body = `{"state":true,"cid":"94"}`
		}
	default:
		return nil, fmt.Errorf("unexpected endpoint")
	}
	return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body)), Header: http.Header{}}, nil
}
func startWebTest(t *testing.T, h http.Handler, account string) string {
	s := drivePost(t, h, "action=web&account="+account, "检查授权")
	m := regexp.MustCompile("/drives/qr/([a-f0-9]+)").FindStringSubmatch(s)
	if len(m) != 2 || get(h, m[0], "").Code != 200 {
		t.Fatal("missing web QR")
	}
	return m[1]
}
func TestWebDirectoryConfirmation(t *testing.T) {
	for _, mode := range []string{"lost", "later", "missing", "mismatch"} {
		t.Run(mode, func(t *testing.T) {
			l := openTest(t, t.TempDir())
			f := &webFixture{t: t, uid: "12", status: 2, mkdirCase: mode}
			l.transport = f
			h := handler(t, l)
			drivePost(t, h, "action=poll&session="+startWebTest(t, h, ""), "测试视频")
			want := "已找到同名目录"
			if mode == "missing" || mode == "mismatch" {
				want = "创建未确认"
			}
			s := drivePost(t, h, "action=mkdir&account=web115:12&parent=91&title=新建目录", want)
			if f.creates != 1 || strings.Contains(s, "已创建目录") {
				t.Fatal("duplicate or unconfirmed write")
			}
			if mode == "later" && (!strings.Contains(s, `name="folder" value="93"`) || !strings.Contains(s, `name="offset" value="1"`)) {
				t.Fatal("wrong result page")
			}
		})
	}
}
func TestWebScanStates(t *testing.T) {
	l := openTest(t, t.TempDir())
	f := &webFixture{t: t, uid: "12"}
	l.transport = f
	h := handler(t, l)
	id := startWebTest(t, h, "")
	r := httptest.NewRequest("GET", "/drives/qr/"+id, nil)
	r.SetBasicAuth("admin", password)
	r.AddCookie(&http.Cookie{Name: sessionName, Value: "different-session"})
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != 404 {
		t.Fatal("QR visible to another session")
	}
	drivePost(t, h, "action=poll&session="+id, "等待扫码")
	f.status = 1
	drivePost(t, h, "action=poll&session="+id, "已扫码")
	drivePost(t, h, "action=cancel&session="+id, "添加 WebDAV")
	drivePost(t, h, "action=poll&session="+id, "已过期")
	for _, status := range []int{-1, -2, 5} {
		f.status = status
		drivePost(t, h, "action=poll&session="+startWebTest(t, h, ""), "失效或取消")
	}
	if f.exchanges != 0 {
		t.Fatal("exchanged before confirmation")
	}
}
func TestWebDriveIsolation(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	ctx := t.Context()
	f := &webFixture{t: t, uid: "12", status: 2}
	l.transport = f
	h := handler(t, l)
	must(t, l.bind(ctx, Drive{}, "115:12", "", credential{Access: "oauth", Refresh: "keep"}, time.Now().Unix()+7200))
	id := startWebTest(t, h, "")
	drivePost(t, h, "action=poll&session="+id, "测试视频")
	drivePost(t, h, "action=poll&session="+id, "已过期")
	drivePost(t, h, "action=browse&account=web115:12&parent=0&offset=2", "第二页目录")
	drivePost(t, h, "action=select&account=web115:12&parent=0&offset=0&folder=1&name=A", "目录已变更")
	drivePost(t, h, "action=select&account=web115:12&parent=0&offset=2&folder=92&name=A", "上传目录已绑定")
	drivePost(t, h, "action=mkdir&account=web115:12&parent=91&title=..", "创建未确认")
	drivePost(t, h, "action=mkdir&account=web115:12&parent=91&title=新建目录", "已创建目录")
	drivePost(t, h, "action=select&account=web115:12&parent=91&offset=0&folder=93&name=B", "上传目录已绑定")
	if f.creates != 1 {
		t.Fatal("unexpected mkdir count")
	}
	drivePost(t, h, "action=select&account=web115:12&parent=0&offset=2&folder=92&name=RO&readonly=on", "目录已绑定为只读")
	drivePost(t, h, "action=policy&target=RO&mode=instant&at=01:00&budget=1", "可写目标")
	drivePost(t, h, "action=remove&name=RO&confirm=on", "已移除目标")
	drivePost(t, h, "action=policy&target=A&mode=instant&at=01:00&budget=1", "设置已保存")
	drivePost(t, h, "action=remove&name=A&confirm=on", "不能移除")
	drivePost(t, h, "action=policy&mode=off&budget=0", "设置已保存")
	drivePost(t, h, "action=forget&account=web115:12&confirm=on", "请先确认")
	f.uid = "13"
	drivePost(t, h, "action=poll&session="+startWebTest(t, h, "web115:12"), "账号不匹配")
	if _, err := l.unlock(ctx, "web115:13"); err == nil {
		t.Fatal("wrong account bound")
	}
	drivePost(t, h, "action=poll&session="+startWebTest(t, h, ""), "测试视频")
	l.Close()
	data, e := os.ReadFile(filepath.Join(root, "tg2cloud-media-v1", "media.db"))
	must(t, e)
	if strings.Contains(string(data), "private-") {
		t.Fatal("unencrypted cookie in database")
	}
	l = openTest(t, root)
	l.transport = f
	h = handler(t, l)
	l.renewDue(ctx)
	if c, e := l.unlock(ctx, "115:12"); e != nil || c.Access != "oauth" {
		t.Fatal("OAuth overwritten")
	}
	if c, e := l.unlock(ctx, "web115:13"); e != nil || !strings.Contains(c.Cookie, "13_test") {
		t.Fatal("missing other session")
	}
	f.uid = "12"
	drivePost(t, h, "action=check&name=A", "目录读取成功")
	f.temporary = true
	drivePost(t, h, "action=check&name=B", "连接失败")
	old, e := l.unlock(ctx, "web115:12")
	must(t, e)
	f.temporary = false
	f.invalid = true
	drivePost(t, h, "action=check&name=A", "需重新扫码")
	if _, e = l.unlock(ctx, "web115:12"); e == nil {
		t.Fatal("expired session accepted")
	}
	f.invalid = false
	drivePost(t, h, "action=poll&session="+startWebTest(t, h, "web115:12"), "测试视频")
	l.noteWebFailure(ctx, "web115:12", old, p115.ErrReauthorize)
	drivePost(t, h, "action=check&name=B", "目录读取成功")
	drivePost(t, h, "action=forget&account=web115:13&confirm=on", "已移除本机授权")
	if _, e = l.unlock(ctx, "web115:13"); e == nil {
		t.Fatal("forgotten session available")
	}
	drivePost(t, h, "action=remove&name=A&confirm=on", "已移除目标")
	drivePost(t, h, "action=check&name=B", "目录读取成功")
	drivePost(t, h, "action=remove&name=B&confirm=on", "已移除目标")
	drivePost(t, h, "action=forget&account=web115:12&confirm=on", "已移除本机授权")
	if c, e := l.unlock(ctx, "115:12"); e != nil || c.Access != "oauth" {
		t.Fatal("removing web login revoked OAuth")
	}
}
