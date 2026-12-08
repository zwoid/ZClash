mod maps;
mod mem;
mod scan;
mod server;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("serve") => {
            let port = match args.get(2).map(|p| p.parse::<u16>()) {
                None => 47800,
                Some(Ok(p)) => p,
                Some(Err(_)) => {
                    eprintln!("bad port");
                    std::process::exit(2);
                }
            };
            if let Err(e) = server::serve(port) {
                eprintln!("crmem: {e}");
                std::process::exit(1);
            }
        }
        Some("version") => println!("crmem {}", server::VERSION),
        _ => {
            eprintln!("usage: crmem serve [port]   (default 47800, loopback only)\n       crmem version");
            std::process::exit(2);
        }
    }
}
