import sys

if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) > 1 else ""
    if role == "host":
        from . import host
        host.main()
    elif role == "endpoint":
        from . import endpoint
        endpoint.main()
    elif role == "setup":
        from . import setup
        setup.main(sys.argv[2:])
    else:
        sys.exit("host, endpoint or setup")
