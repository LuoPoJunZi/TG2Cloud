package library

import (
	"fmt"
	"strings"
	"testing"
)

func TestAdminWorkspace(t *testing.T) {
	l := openTest(t, t.TempDir())
	for i := 1; i <= 9; i++ {
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,1024,90000,1280,720,'vp9','video/webm',?,NULL)", fmt.Sprintf("%064x", i), fmt.Sprintf("film%d.webm", i), i)
		must(t, err)
	}
	for _, tc := range []struct {
		path, want string
		overview   bool
	}{
		{"/admin", "最近入库", true},
		{"/admin?library=1", "displayMode", false},
		{"/admin?q=film1", "film1", false},
		{"/tasks", "jobDetail", false},
		{"/drives", "115 网盘", false},
		{"/setup", "配置中心", false},
	} {
		body := requestAs(t, l, taskAdmin, tc.path, "", 200)
		if !strings.Contains(body, tc.want) || !strings.Contains(body, "a-bottom") || !strings.Contains(body, `<script nonce="`) || strings.Contains(body, "<script>") || strings.Contains(body, `id="activeJobs"`) != tc.overview {
			t.Errorf("dashboard routing/nonce %s", tc.path)
		}
		if tc.overview && strings.Count(body, `<li id="video-`) != 7 {
			t.Error("recent items limit")
		}
		if tc.path == "/admin?library=1" && strings.Count(body, `<li id="video-`) != 9 {
			t.Error("full library truncated")
		}
	}
	editor := requestAs(t, l, identity{Name: "editor", Role: "editor"}, "/admin", "", 200)
	for _, url := range []string{"/tasks", "/drives", "/telegram", "/setup", "/accounts"} {
		if strings.Contains(editor, `href="`+url) {
			t.Errorf("privileged navigation %s", url)
		}
	}
}
