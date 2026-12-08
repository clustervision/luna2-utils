# qemu-user static interpreters for aarch64 controllers — build record

Built 2026-12-08, natively on Fedora 44 aarch64 (kernel 6.19.10-300.fc44.aarch64).

## Inputs

    qemu-11.0.2.tar.xz  https://download.qemu.org/qemu-11.0.2.tar.xz
    sha256  3745f6ea88e2e87fe0dc838b2b1d4e0a770bf48e01a1d5a186842a1fff76ccf5
    gpg     Good signature, RSA key CEACC9E15534EBABB82D3FA03353C9CEF108B584

    gcc-16.2.1-3.fc44.aarch64
    glibc-static-2.43-9.fc44.aarch64
    glib2-static-2.88.4-1.fc44.aarch64
    glib2-devel-2.88.4-1.fc44.aarch64
    pcre2-static-10.49-1.fc44.aarch64
    zlib-ng-compat-static-2.3.3-3.fc44.aarch64
    binutils-2.46.1-1.fc44.aarch64
    meson-1.11.2-2.fc44.noarch
    ninja-build-1.13.2-2.fc44.aarch64
    python3-3.14.3-2.fc44.aarch64
    make-4.4.1-12.fc44.aarch64

## Commands

    mkdir -p /root/qemu-build/src /root/qemu-build/out
    dnf -y --setopt=install_weak_deps=False install \
        bash coreutils gcc make ninja-build meson python3 pkgconf pkgconf-pkg-config \
        glibc-static glib2-devel glib2-static pcre2-devel pcre2-static \
        zlib-ng-compat-devel zlib-ng-compat-static \
        xz bzip2 curl diffutils findutils file binutils tar
    cd /root/qemu-build/src
    curl -fL --retry 3 -o qemu-11.0.2.tar.xz     https://download.qemu.org/qemu-11.0.2.tar.xz
    curl -fL --retry 3 -o qemu-11.0.2.tar.xz.sig https://download.qemu.org/qemu-11.0.2.tar.xz.sig
    sha256sum qemu-11.0.2.tar.xz
    GNUPGHOME=/root/qemu-build/gnupg gpg --keyserver hkps://keys.openpgp.org \
        --recv-keys CEACC9E15534EBABB82D3FA03353C9CEF108B584
    GNUPGHOME=/root/qemu-build/gnupg gpg --verify qemu-11.0.2.tar.xz.sig qemu-11.0.2.tar.xz
    tar -xJf qemu-11.0.2.tar.xz
    mkdir -p qemu-11.0.2/build-user-static && cd qemu-11.0.2/build-user-static
    ../configure --static --disable-system --disable-tools --disable-docs \
        --target-list=aarch64-linux-user,riscv64-linux-user,x86_64-linux-user
    make -j16
    for t in aarch64 riscv64 x86_64; do
      strip -o /root/qemu-build/out/qemu-$t-static qemu-$t
    done

## Result

    7678648  1a001526e9b392b64e7c747d7f6811bf3af26ede6b00f34bd8a42dfcf1ec78f2  qemu-aarch64-static
    5489944  e48e961579be17d630a5c8c1f246e6d6022544f40946ca88fb63a4dc588dbaac  qemu-riscv64-static
    4710832  ea39e488a6b56749a723e5a965f903b39d8b4c2192b4bee65823eb075ee8133c  qemu-x86_64-static

All three: ELF64 AArch64, static-pie, stripped, no PT_INTERP, no DT_NEEDED,
NT_GNU_ABI_TAG Linux 3.7.0, `--version` reports 11.0.2.
