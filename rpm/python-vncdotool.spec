# A basic RPM packaging for VNCDoTool with Python 3.

Name:           python3-vncdotool
Version:        2.0.0
Release:        0%{?dist}
Summary:        A CLI and Python library to automate and test anything that runs a VNC server
License:        MIT
URL:            https://pypi.org/project/vncdotool/
Source0:        https://files.pythonhosted.org/packages/57/7e/2406fa924bfdd7c5f62adc9550d6e442b0b3b4d606d56fd9aa5681f225d5/vncdotool-%{version}.tar.gz

BuildArch:      noarch

BuildRequires:  gcc
BuildRequires:  redhat-rpm-config
BuildRequires:  python3-devel
BuildRequires:  python3-hatchling
Requires:       python3-twisted
Requires:       python3-pillow
Requires:       python3-cryptography
Requires:       python3-autobahn


%description
A CLI and Python library to automate and test anything that runs a VNC server


%prep
%setup -q -n vncdotool-%{version}

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files vncdotool

%files -f %{pyproject_files}
%{_bindir}/vncdo
%{_bindir}/vncdo-replay
%{_bindir}/vncdotool
%{_bindir}/vnclog
