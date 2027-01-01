package library

import (
	"fmt"
	"strings"
	"testing"
)

func TestMediaNavigationScope(t *testing.T) {
	l := openTest(t, t.TempDir())
	for i := 1; i <= 3; i++ {
		id := fmt.Sprintf("%064x", i)
		_, err := l.db.Exec("INSERT INTO videos VALUES(?,?,1024,90000,1280,720,'vp9','video/webm',?,NULL)", id, fmt.Sprintf("item%d.webm", i), i)
		must(t, err)
	}
	viewer := identity{Name: "member", Role: "viewer"}
	for i := 1; i <= 3; i++ {
		id := fmt.Sprintf("%064x", i)
		url := "/watch/" + id + "?q=item&sort=old&from=admin"
		body := requestAs(t, l, viewer, url, "", 200)
		if strings.Contains(body, "返回管理") || strings.Contains(body, `href="/admin`) || strings.Contains(body, "from=admin") || !strings.Contains(body, "sort=old#video-"+id) {
			t.Fatal("viewer received management navigation or lost filter")
		}
		if strings.Contains(body, ">上一部<") != (i > 1) || strings.Contains(body, ">下一部<") != (i < 3) {
			t.Fatal("adjacent links did not respect page boundaries")
		}
		admin := requestAs(t, l, taskAdmin, url, "", 200)
		if !strings.Contains(admin, "返回管理") || !strings.Contains(admin, "/admin?q=item&amp;sort=old#video-"+id) {
			t.Fatal("management return path lost")
		}
	}
	id := fmt.Sprintf("%064x", 1)
	body := requestAs(t, l, viewer, "/watch/"+id+"?view=favorites", "", 200)
	if strings.Contains(body, "下一部") || strings.Contains(body, "上一部") {
		t.Fatal("adjacent links escaped active collection")
	}
	home := requestAs(t, l, viewer, "/?q=item", "", 200)
	if !strings.Contains(home, "清除筛选") || strings.Contains(home, `href="/admin`) {
		t.Fatal("viewer filters or access")
	}
}

func TestManagementShell(t *testing.T) {
	l := openTest(t, t.TempDir())
	body := requestAs(t, l, taskAdmin, "/admin", "", 200)
	for _, marker := range []string{"class=\"admin-shell\"", "class=\"admin-sidebar\"", "网盘管理", "视频管理", "配置中心", "class=\"admin-current-page-header\""} {
		if !strings.Contains(body, marker) {
			t.Fatalf("management shell missing %q", marker)
		}
	}
	if strings.Contains(body, `class="wrap bar"`) || strings.Contains(body, "<form role=\"search\"") {
		t.Fatal("management shell rendered the public header")
	}
	editor := requestAs(t, l, identity{Name: "editor", Role: "editor"}, "/admin", "", 200)
	if strings.Contains(editor, "网盘管理") || strings.Contains(editor, "归档任务") || strings.Contains(editor, "账号管理") {
		t.Fatal("editor received administrator-only navigation")
	}
	setup := requestAs(t, l, taskAdmin, "/setup", "", 200)
	for _, marker := range []string{"配置中心", "Telegram", "媒体生成", "媒体处理", "账号与权限"} {
		if !strings.Contains(setup, marker) {
			t.Fatalf("configuration center missing %q", marker)
		}
	}
	if strings.Contains(setup, "服务器终端登录") {
		t.Fatal("configuration center still advertises terminal-only listener setup")
	}
}
