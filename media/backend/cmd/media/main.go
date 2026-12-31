// Command media imports explicitly selected local videos or serves a private
// loopback library. It does not start the 115 validation program.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/library"
)

func run(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("media", flag.ContinueOnError)
	root := flags.String("data", "", "dedicated Media data parent (required)")
	port := flags.Int("port", 17880, "loopback HTTP port")
	var s secureSite
	flags.StringVar(&s.domain, "domain", "", "optional dedicated public DNS name")
	flags.BoolVar(&s.proxy, "proxy", false, "the public HTTPS endpoint is an Nginx reverse proxy")
	flags.IntVar(&s.port, "https-port", 8443, "HTTPS port for -domain")
	flags.StringVar(&s.cert, "tls-cert", "", "PEM certificate chain")
	flags.StringVar(&s.key, "tls-key", "", "PEM private key file")
	flags.StringVar(&s.snapshot, "security-snapshot", "", "repository security/snapshot.json")
	inbox := flags.String("bot-inbox", "", "absolute path of the dedicated Media Bot downloads directory")
	if err := flags.Parse(args); err != nil {
		return err
	}
	action := flags.Arg(0)
	if (s.domain == "" && (s.cert != "" || s.key != "" || s.snapshot != "" || s.port != 8443 || s.proxy)) || (s.domain != "" && action != "serve") || (s.proxy && (s.cert != "" || s.key != "" || s.snapshot != "")) {
		return errors.New("use -domain, -tls-cert, -tls-key and -security-snapshot together with serve")
	}
	if *root == "" || action == "" || (action == "import" && flags.NArg() < 2) || (action == "serve" && (flags.NArg() != 1 || *port < 1 || *port > 65535)) {
		return errors.New("usage: media -data DIR [-port 17880] import|serve|drive|policy|archive|jobs|status")
	}
	lib, err := library.Open(*root)
	if err != nil {
		return errors.New("cannot open Media library; check directory and schema")
	}
	defer lib.Close()
	if action != "serve" && action != "import" {
		return manage(ctx, lib, flags.Args())
	}
	if action == "import" {
		failed := 0
		for i, input := range flags.Args()[1:] {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			v, err := lib.Import(ctx, input)
			if err != nil {
				failed++
				var pathErr *os.PathError
				if errors.As(err, &pathErr) {
					err = pathErr.Err
				}
				fmt.Fprintf(os.Stderr, "input %d failed: %v\n", i+1, err)
				continue
			}
			fmt.Printf("input=%d id=%s size=%d resolution=%dx%d duration_ms=%d cover=%t\n", i+1, v.ID, v.Size, v.Width, v.Height, v.Duration, v.HasCover)
		}
		if failed != 0 {
			return fmt.Errorf("%d imports failed; inputs retained", failed)
		}
		return nil
	}
	password := os.Getenv("TG2CLOUD_MEDIA_PASSWORD")
	handler, err := lib.Handler(password)
	if err != nil {
		return errors.New("TG2CLOUD_MEDIA_PASSWORD 无效；新安装请在网站首次设置向导中设置管理员密码")
	}
	if *inbox != "" {
		secret := os.Getenv("TG2CLOUD_MEDIA_HANDOFF_KEY")
		if secret != "" && secret == password {
			return errors.New("use a separate Media Bot secret")
		}
		handler, err = lib.WithBot(handler, *inbox, secret)
		if err != nil {
			return err
		}
	}
	unlock, err := lib.ServiceLock()
	if err != nil {
		return err
	}
	defer unlock()
	ln, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", *port))
	if err != nil {
		return err
	}
	defer ln.Close()
	var public net.Listener
	var site http.Handler
	if s.domain != "" && s.proxy {
		lib.SetMediaHTTPS(s.domain)
		fmt.Printf("TG2Cloud Media  http://127.0.0.1:%d (Nginx HTTPS %s)\n", *port, s.domain)
	} else if s.domain != "" {
		public, site, err = s.listen(lib, password)
		if err != nil {
			return err
		}
		defer public.Close()
		lib.SetMediaHTTPS(s.authority())
		fmt.Printf("TG2Cloud Media  https://%s/\n", s.authority())
	}
	worker, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() { defer close(done); lib.Run(worker) }()
	err = runServers(ctx, ln, public, handler, site)
	cancel()
	<-done
	return err
}

func manage(ctx context.Context, l *library.Library, args []string) error {
	printResult := func(v any, err error) error {
		if err != nil {
			return err
		}
		return json.NewEncoder(os.Stdout).Encode(v)
	}
	switch args[0] {
	case "drive":
		if len(args) == 3 && args[1] == "check" {
			if err := l.CheckDrive(ctx, args[2]); err != nil {
				return err
			}
			fmt.Println("directory readable; write permission not tested")
			return nil
		}
		if len(args) == 2 && args[1] == "list" {
			return printResult(l.Drives(ctx))
		}
		if len(args) == 3 && args[1] == "remove" {
			return l.RemoveDrive(ctx, args[2])
		}
		if len(args) == 6 && args[1] == "add" && (args[5] == "ro" || args[5] == "rw") {
			return l.AddDrive(ctx, library.Drive{Name: args[2], Kind: args[3], Folder: args[4], ReadOnly: args[5] == "ro"})
		}
		return errors.New("drive list | drive add NAME 115|webdav DIRECTORY ro|rw | drive check NAME | drive remove NAME")
	case "policy":
		if len(args) == 2 && args[1] == "off" {
			return l.Configure(ctx, library.Policy{Mode: "off"})
		}
		opts := flag.NewFlagSet("policy", flag.ContinueOnError)
		at := opts.String("at", "01:00", "daily start, service local time")
		budget := opts.Int64("budget-mib", 0, "managed media capacity")
		release := opts.Bool("release", false, "release managed local file after verification")
		if err := opts.Parse(args[1:]); err != nil {
			return err
		}
		if opts.NArg() != 2 || *budget < 0 || *budget > 1<<35 {
			return errors.New("policy [-at HH:MM] [-budget-mib N] [-release] instant|daily|smart NAME")
		}
		return l.Configure(ctx, library.Policy{Target: opts.Arg(1), Mode: opts.Arg(0), At: *at, Budget: *budget << 20, Release: *release})
	case "archive":
		if len(args) == 2 {
			return l.Queue(ctx, args[1])
		}
	case "jobs":
		if len(args) == 1 {
			return printResult(l.Jobs(ctx))
		}
	case "status":
		if len(args) == 1 {
			return printResult(l.Status(ctx))
		}
	}
	return errors.New("unknown command or invalid arguments")
}

func serve(ctx context.Context, ln net.Listener, handler http.Handler) error {
	server := &http.Server{Handler: handler, MaxHeaderBytes: 32 << 10, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 30 * time.Second, IdleTimeout: 60 * time.Second}
	if addr, ok := ln.Addr().(*net.TCPAddr); ok && addr.IP.IsLoopback() {
		fmt.Printf("TG2Cloud Media  http://%s/\n", ln.Addr())
	}
	done := make(chan error, 1)
	go func() { done <- server.Serve(ln) }()
	select {
	case err := <-done:
		return err
	case <-ctx.Done():
		deadline, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		return server.Shutdown(deadline)
	}
}
func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:]); err != nil && !errors.Is(err, flag.ErrHelp) {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
